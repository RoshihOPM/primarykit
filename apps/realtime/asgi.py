"""Authenticated ASGI WebSocket transport for explicitly addressed private dialogues.

No implicit subscriptions. The database sequence is the authoritative cursor;
periodic reads work across workers without Redis, at a deliberate scaling cost.
"""

import asyncio
import json
import logging
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs
from uuid import UUID

from asgiref.sync import sync_to_async
from django.apps import apps as django_apps
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import close_old_connections
from django.http import Http404
from rest_framework import exceptions as drf_exceptions
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.utils import get_md5_hash_password

from apps.users.authentication import VerifiedJWTAuthentication

logger = logging.getLogger(__name__)

MAX_FRAME_BYTES = 8192
POLL_INTERVAL_SECONDS = 2

# Close codes: 4401 credentials rejected/expired/revoked, 4403 access lost,
# 4429 per-user socket cap, 4503 per-process socket cap, 1011 server-side failure.
_AUTH_ERRORS = (TokenError, drf_exceptions.AuthenticationFailed)
_ACCESS_ERRORS = (
    PermissionError,
    PermissionDenied,
    drf_exceptions.PermissionDenied,
    drf_exceptions.NotFound,
    Http404,
    ObjectDoesNotExist,
)

# Counters are per process and only touched from the event loop, so no lock is needed.
_open_sockets = 0
_user_sockets = Counter()
_db_executor = None


def _executor():
    """Small bounded pool: sockets must not share Django's single thread-sensitive thread."""
    global _db_executor
    if _db_executor is None:
        _db_executor = ThreadPoolExecutor(
            max_workers=max(1, getattr(settings, "REALTIME_DB_THREADS", 4)),
            thread_name_prefix="realtime-db",
        )
    return _db_executor


def _fresh_connection_call(func, kwargs):
    # WebSocket scopes never fire request_started/request_finished, so stale or
    # broken connections on pool threads must be discarded here.
    close_old_connections()
    try:
        return func(**kwargs)
    finally:
        close_old_connections()


async def _db(func, **kwargs):
    return await sync_to_async(
        _fresh_connection_call, thread_sensitive=False, executor=_executor()
    )(func, kwargs)


def _authenticate_access_token(*, raw_token):
    auth = VerifiedJWTAuthentication()
    validated = auth.get_validated_token(raw_token)
    user = auth.get_user(validated)
    return user.pk, int(validated["exp"]), validated.get(jwt_settings.REVOKE_TOKEN_CLAIM)


def _read_events(*, user_id, dialogue_id, after, revoke_claim):
    from apps.chat.serializers import MessageReadSerializer
    from apps.chat.services import visible_messages
    from apps.users.models import User

    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None or (
        getattr(settings, "AUTH_REQUIRE_EMAIL_VERIFICATION", True) and not user.email_verified
    ):
        raise PermissionError("Account is no longer active.")
    if jwt_settings.CHECK_REVOKE_TOKEN and revoke_claim != get_md5_hash_password(user.password):
        # Password changed after the token was issued: same rule as new connections.
        raise drf_exceptions.AuthenticationFailed("Token is no longer valid.")
    _, rows = visible_messages(actor=user, dialogue_id=dialogue_id, after=after, limit=50)
    return [{"type": "message", **MessageReadSerializer(row).data} for row in rows]


async def _close(send, code):
    await send({"type": "websocket.close", "code": code})


async def _close_unexpected(send, exc):
    # Exception type only: messages may embed tokens, SQL parameters or identifiers.
    logger.error("Realtime WebSocket closed after unexpected %s", type(exc).__name__)
    await _close(send, 1011)


async def websocket_application(scope, receive, send):
    global _open_sockets
    if not django_apps.is_installed("apps.chat"):
        return await _close(send, 4404)
    path = scope.get("path", "")
    parts = path.strip("/").split("/")
    if len(parts) != 4 or parts[:3] != ["ws", "v1", "chats"]:
        return await _close(send, 4404)
    try:
        dialogue_id = UUID(parts[3])
        query = parse_qs(scope.get("query_string", b"").decode("ascii"))
        if set(query) - {"after"} or len(query.get("after", [])) > 1:
            return await _close(send, 4400)
        after = int(query.get("after", ["0"])[0])
        if after < 0:
            return await _close(send, 4400)
    except (ValueError, UnicodeDecodeError, TypeError):
        return await _close(send, 4400)

    headers = {key.lower(): value for key, value in scope.get("headers", [])}
    origin = headers.get(b"origin")
    allowed_origins = getattr(settings, "REALTIME_ALLOWED_ORIGINS", ())
    if origin is not None and origin.decode("latin1") not in allowed_origins:
        return await _close(send, 4403)
    if not getattr(settings, "REALTIME_ENABLED", False):
        return await _close(send, 4403)

    event = await receive()
    if event["type"] != "websocket.connect":
        return await _close(send, 4400)
    await send({"type": "websocket.accept"})
    # Sockets still waiting for credentials count too; a non-positive cap rejects all.
    if _open_sockets >= getattr(settings, "REALTIME_MAX_CONNECTIONS", 200):
        return await _close(send, 4503)
    _open_sockets += 1
    try:
        return await _serve(receive, send, dialogue_id=dialogue_id, after=after)
    finally:
        _open_sockets -= 1


async def _serve(receive, send, *, dialogue_id, after):
    # Access token is never accepted in URLs, logs or WebSocket subprotocols.
    try:
        first = await asyncio.wait_for(receive(), timeout=5)
    except TimeoutError:
        return await _close(send, 4401)
    if first["type"] != "websocket.receive":
        return await _close(send, 4401)
    payload = first.get("text")
    if payload is None or len(payload.encode("utf-8")) > MAX_FRAME_BYTES:
        return await _close(send, 4400)
    try:
        credentials = json.loads(payload)
    except ValueError:
        return await _close(send, 4401)
    if (
        not isinstance(credentials, dict)
        or set(credentials) != {"type", "access_token"}
        or credentials["type"] != "authenticate"
        or not isinstance(credentials["access_token"], str)
        # A JWT is ASCII. A lone surrogate ("\ud800") or any other non-ASCII token
        # cannot be encoded for verification: refuse it as a failed login here,
        # not as an unexpected error after a database round trip.
        or not credentials["access_token"].isascii()
    ):
        return await _close(send, 4401)
    try:
        user_id, expires_at, revoke_claim = await _db(
            _authenticate_access_token, raw_token=credentials["access_token"]
        )
    except _AUTH_ERRORS:
        return await _close(send, 4401)
    except Exception as exc:
        return await _close_unexpected(send, exc)

    if _user_sockets[user_id] >= getattr(settings, "REALTIME_MAX_CONNECTIONS_PER_USER", 5):
        return await _close(send, 4429)
    _user_sockets[user_id] += 1
    try:
        return await _stream(
            receive,
            send,
            expires_at=expires_at,
            after=after,
            read={"user_id": user_id, "dialogue_id": dialogue_id, "revoke_claim": revoke_claim},
        )
    finally:
        _user_sockets[user_id] -= 1
        if _user_sockets[user_id] <= 0:
            del _user_sockets[user_id]


async def _stream(receive, send, *, expires_at, after, read):
    try:
        # Confirm access before emitting READY or any event metadata.
        await _db(_read_events, after=after, **read)
    except (*_AUTH_ERRORS, *_ACCESS_ERRORS):
        # Authentication/authorization errors are intentionally indistinguishable.
        return await _close(send, 4401)
    except Exception as exc:
        return await _close_unexpected(send, exc)

    await send({"type": "websocket.send", "text": json.dumps({"type": "ready", "after": after})})
    while True:
        if time.time() >= expires_at:
            return await _close(send, 4401)
        try:
            events = await _db(_read_events, after=after, **read)
        except _AUTH_ERRORS:
            # Password changed since the token was issued -> reauthenticate.
            return await _close(send, 4401)
        except _ACCESS_ERRORS:
            # Revoked membership, deleted dialogue, deactivated account -> no further data.
            return await _close(send, 4403)
        except Exception as exc:
            return await _close_unexpected(send, exc)
        for event in events:
            await send({"type": "websocket.send", "text": json.dumps(event, default=str)})
            after = event["sequence"]
        try:
            inbound = await asyncio.wait_for(receive(), timeout=POLL_INTERVAL_SECONDS)
        except TimeoutError:
            continue
        if inbound["type"] == "websocket.disconnect":
            return
        # Read-only transport. Writes and acknowledgments use the HTTP API.
        return await _close(send, 4400)
