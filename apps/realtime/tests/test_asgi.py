"""WebSocket negative-auth, Origin and reconnect replay tests."""

import asyncio
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.apps import apps as django_apps
from django.db import connection as db_connection
from django.db import connections
from django.test import override_settings
from rest_framework_simplejwt.tokens import RefreshToken

from apps.realtime import asgi
from apps.realtime.asgi import websocket_application
from apps.users.models import User

pytestmark = pytest.mark.django_db(transaction=True)

DB_THREADS = 4


@pytest.fixture(autouse=True)
def realtime_db_pool(monkeypatch):
    """Give each test its own pool and close every pool thread's connection afterwards.

    Otherwise a pool thread can keep the test PostgreSQL database open at teardown.
    """
    pool = ThreadPoolExecutor(max_workers=DB_THREADS, thread_name_prefix="realtime-db-test")
    monkeypatch.setattr(asgi, "_db_executor", pool)
    monkeypatch.setattr(asgi, "POLL_INTERVAL_SECONDS", 0.05)
    yield pool
    barrier = threading.Barrier(DB_THREADS)

    def close_thread_connections():
        barrier.wait(timeout=10)  # Forces one cleanup task onto every pool thread.
        connections.close_all()

    for future in [pool.submit(close_thread_connections) for _ in range(DB_THREADS)]:
        future.result(timeout=10)
    pool.shutdown(wait=True)
    assert asgi._open_sockets == 0
    assert not asgi._user_sockets


async def connection(path, frames, *, query=b"", origin=None):
    sent = []
    queue = asyncio.Queue()
    for frame in frames:
        queue.put_nowait(frame)

    async def receive():
        return await queue.get()

    async def send(payload):
        sent.append(payload)

    headers = [(b"origin", origin.encode())] if origin else []
    await websocket_application(
        {"type": "websocket", "path": path, "query_string": query, "headers": headers},
        receive,
        send,
    )
    return sent


class LiveSocket:
    """A WebSocket kept open by the test until it disconnects or the server closes it."""

    def __init__(self, path, token):
        self.inbound = asyncio.Queue()
        self.outbound = asyncio.Queue()
        self.inbound.put_nowait({"type": "websocket.connect"})
        self.inbound.put_nowait(
            {
                "type": "websocket.receive",
                "text": json.dumps({"type": "authenticate", "access_token": token}),
            }
        )
        self.task = asyncio.ensure_future(
            websocket_application(
                {"type": "websocket", "path": path, "query_string": b"", "headers": []},
                self.inbound.get,
                self.outbound.put,
            )
        )

    async def next_type_or_code(self):
        """Skip accept; return "ready"/"message" or the numeric close code."""
        while True:
            item = await asyncio.wait_for(self.outbound.get(), timeout=10)
            if item["type"] == "websocket.send":
                return json.loads(item["text"])["type"]
            if item["type"] == "websocket.close":
                return item["code"]

    async def disconnect(self):
        self.inbound.put_nowait({"type": "websocket.disconnect"})
        await asyncio.wait_for(self.task, timeout=10)


def make_dialogue(prefix):
    from apps.chat.services import create_dialogue

    users = [
        User.objects.create_user(
            email=f"{prefix}-{index}@example.test",
            password="long-password-728",
            email_verified=True,
        )
        for index in range(2)
    ]
    chat = create_dialogue(actor=users[0], recipient_id=users[1].pk)
    tokens = [str(RefreshToken.for_user(who).access_token) for who in users]
    return f"/ws/v1/chats/{chat.pk}/", tokens


@override_settings(REALTIME_ENABLED=True, REALTIME_ALLOWED_ORIGINS=("https://example.test",))
def test_ws_rejects_foreign_origins_and_tokens_in_query():
    if not django_apps.is_installed("apps.chat"):
        pytest.skip("Chat module is not installed.")
    path = "/ws/v1/chats/00000000-0000-0000-0000-000000000001/"
    assert asyncio.run(connection(path, [], origin="https://evil.test"))[-1]["code"] == 4403
    assert asyncio.run(connection(path, [], query=b"token=bad"))[-1]["code"] == 4400


@override_settings(REALTIME_ENABLED=False)
def test_ws_requires_opt_in():
    path = "/ws/v1/chats/00000000-0000-0000-0000-000000000001/"
    expected = 4403 if django_apps.is_installed("apps.chat") else 4404
    assert asyncio.run(connection(path, []))[-1]["code"] == expected


@override_settings(REALTIME_ENABLED=True)
def test_ws_anonymous_connection_never_gets_ready():
    if not django_apps.is_installed("apps.chat"):
        pytest.skip("Chat module is not installed.")
    path = "/ws/v1/chats/00000000-0000-0000-0000-000000000001/"
    frames = [
        {"type": "websocket.connect"},
        {
            "type": "websocket.receive",
            "text": json.dumps({"type": "authenticate", "access_token": "wrong"}),
        },
    ]
    result = asyncio.run(connection(path, frames))
    assert result[-1]["code"] == 4401
    assert all(item["type"] != "websocket.send" for item in result)


@override_settings(REALTIME_ENABLED=True)
def test_ws_verified_scope_replay_and_other_user_denial():
    if not django_apps.is_installed("apps.chat"):
        pytest.skip("Chat module is not installed.")
    from apps.chat.services import create_dialogue, send_message

    user = User.objects.create_user(
        email="ws-member-a@example.test", password="long-password-728", email_verified=True
    )
    friend = User.objects.create_user(
        email="ws-member-b@example.test", password="long-password-728", email_verified=True
    )
    stranger = User.objects.create_user(
        email="ws-member-c@example.test", password="long-password-728", email_verified=True
    )
    chat = create_dialogue(actor=user, recipient_id=friend.pk)
    send_message(actor=user, dialogue_id=chat.pk, body="hello")
    path = f"/ws/v1/chats/{chat.pk}/"

    def frames(who):
        return [
            {"type": "websocket.connect"},
            {
                "type": "websocket.receive",
                "text": json.dumps(
                    {
                        "type": "authenticate",
                        "access_token": str(RefreshToken.for_user(who).access_token),
                    }
                ),
            },
            {"type": "websocket.disconnect"},
        ]

    accepted = asyncio.run(connection(path, frames(user)))
    received = [json.loads(item["text"]) for item in accepted if item["type"] == "websocket.send"]
    assert [item["type"] for item in received] == ["ready", "message"]
    assert received[1]["sequence"] == 1
    assert received[1]["body"] == "hello"
    replay = asyncio.run(connection(path, frames(friend), query=b"after=1"))
    assert [
        json.loads(item["text"])["type"] for item in replay if item["type"] == "websocket.send"
    ] == ["ready"]
    blocked = asyncio.run(connection(path, frames(stranger)))
    assert blocked[-1]["code"] == 4401
    assert all(item["type"] != "websocket.send" for item in blocked)


def test_realtime_without_chat_fails_closed():
    if django_apps.is_installed("apps.chat"):
        pytest.skip("Real-time only project required.")
    path = "/ws/v1/chats/00000000-0000-0000-0000-000000000001/"
    assert asyncio.run(connection(path, []))[-1]["code"] == 4404


@pytest.mark.skipif(db_connection.vendor != "postgresql", reason="Requires PostgreSQL backends.")
@override_settings(REALTIME_ENABLED=True)
def test_ws_recovers_after_database_connection_is_terminated(monkeypatch):
    if not django_apps.is_installed("apps.chat"):
        pytest.skip("Chat module is not installed.")
    path, (user, _) = make_dialogue("ws-dropped")
    # Persistent connections, as behind a pooler or with DB_CONN_MAX_AGE > 0.
    monkeypatch.setitem(connections.settings["default"], "CONN_MAX_AGE", 600)
    with db_connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        test_backend = cursor.fetchone()[0]

    def terminate_transport_backends():
        # Only this test database's backends, except the test's own two connections:
        # what is left belongs to the transport's database threads.
        try:
            with db_connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid NOT IN (pg_backend_pid(), %s)",
                    [test_backend],
                )
                return cursor.fetchone()[0]
        finally:
            connections.close_all()

    async def scenario():
        first = LiveSocket(path, user)
        assert await first.next_type_or_code() == "ready"
        await first.disconnect()
        assert await asyncio.to_thread(terminate_transport_backends) >= 1
        results = []
        for _ in range(DB_THREADS * 2):  # Reach every pool thread.
            socket = LiveSocket(path, user)
            results.append(await socket.next_type_or_code())
            await socket.disconnect()
        return results

    assert asyncio.run(scenario()) == ["ready"] * (DB_THREADS * 2)


@override_settings(REALTIME_ENABLED=True)
def test_ws_unexpected_failure_is_logged_by_type_only_and_not_reported_as_auth(monkeypatch, caplog):
    if not django_apps.is_installed("apps.chat"):
        pytest.skip("Chat module is not installed.")
    path, (user, _) = make_dialogue("ws-outage")

    def broken(**kwargs):
        raise RuntimeError("secret detail that must not be logged")

    monkeypatch.setattr(asgi, "_read_events", broken)

    async def scenario():
        socket = LiveSocket(path, user)
        code = await socket.next_type_or_code()
        await asyncio.wait_for(socket.task, timeout=10)
        return code

    with caplog.at_level(logging.ERROR, logger="apps.realtime.asgi"):
        assert asyncio.run(scenario()) == 1011
    assert "RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text


@override_settings(REALTIME_ENABLED=True)
def test_ws_database_reads_of_different_sockets_run_concurrently(monkeypatch):
    if not django_apps.is_installed("apps.chat"):
        pytest.skip("Chat module is not installed.")
    path, users = make_dialogue("ws-parallel")
    both_reading = threading.Barrier(2)
    read_events = asgi._read_events

    def slow_read(**kwargs):
        # Breaks (-> close 1011/4401) unless two sockets are inside a read at once.
        both_reading.wait(timeout=5)
        return read_events(**kwargs)

    monkeypatch.setattr(asgi, "_read_events", slow_read)

    async def scenario():
        sockets = [LiveSocket(path, who) for who in users]
        results = [await socket.next_type_or_code() for socket in sockets]
        monkeypatch.setattr(asgi, "_read_events", read_events)
        for socket in sockets:
            await socket.disconnect()
        return results

    assert asyncio.run(scenario()) == ["ready", "ready"]


@override_settings(REALTIME_ENABLED=True, REALTIME_MAX_CONNECTIONS_PER_USER=1)
def test_ws_per_user_cap_fails_closed_and_is_released_on_disconnect():
    if not django_apps.is_installed("apps.chat"):
        pytest.skip("Chat module is not installed.")
    path, (user, friend) = make_dialogue("ws-user-cap")

    async def scenario():
        first = LiveSocket(path, user)
        results = [await first.next_type_or_code()]
        second = LiveSocket(path, user)
        results.append(await second.next_type_or_code())
        other_user = LiveSocket(path, friend)
        results.append(await other_user.next_type_or_code())
        await first.disconnect()
        await other_user.disconnect()
        third = LiveSocket(path, user)
        results.append(await third.next_type_or_code())
        await third.disconnect()
        return results

    assert asyncio.run(scenario()) == ["ready", 4429, "ready", "ready"]


@override_settings(REALTIME_ENABLED=True, REALTIME_MAX_CONNECTIONS=1)
def test_ws_per_process_cap_fails_closed_and_is_released_on_disconnect():
    if not django_apps.is_installed("apps.chat"):
        pytest.skip("Chat module is not installed.")
    path, (user, friend) = make_dialogue("ws-process-cap")

    async def scenario():
        first = LiveSocket(path, user)
        results = [await first.next_type_or_code()]
        second = LiveSocket(path, friend)
        results.append(await second.next_type_or_code())
        await first.disconnect()
        third = LiveSocket(path, friend)
        results.append(await third.next_type_or_code())
        await third.disconnect()
        return results

    assert asyncio.run(scenario()) == ["ready", 4503, "ready"]


@override_settings(REALTIME_ENABLED=True)
def test_ws_open_socket_is_closed_after_password_change():
    if not django_apps.is_installed("apps.chat"):
        pytest.skip("Chat module is not installed.")
    path, (user, friend) = make_dialogue("ws-revoked")
    account = User.objects.get(email="ws-revoked-0@example.test")

    def change_password():
        account.set_password("another-long-password-413")
        account.save(update_fields=["password"])
        connections.close_all()

    async def scenario():
        victim = LiveSocket(path, user)
        bystander = LiveSocket(path, friend)
        results = [await victim.next_type_or_code(), await bystander.next_type_or_code()]
        await asyncio.to_thread(change_password)
        results.append(await victim.next_type_or_code())
        await asyncio.wait_for(victim.task, timeout=10)
        await asyncio.sleep(0.2)  # Several polls: the other participant stays connected.
        assert not bystander.task.done()
        await bystander.disconnect()
        return results

    assert asyncio.run(scenario()) == ["ready", "ready", 4401]


@override_settings(REALTIME_ENABLED=True)
@pytest.mark.parametrize(
    "raw_token",
    [
        '"\\ud800"',
        '"\\udfff.\\ud800.x"',
        '"t\u00f6ken"',
        '"\u0442\u043e\u043a\u0435\u043d"',
        "17",
        "null",
        '["a"]',
    ],
)
def test_ws_non_ascii_or_non_string_token_is_an_auth_failure_not_an_error(
    monkeypatch, caplog, raw_token
):
    if not django_apps.is_installed("apps.chat"):
        pytest.skip("Chat module is not installed.")
    reached_database = []
    original = asgi._authenticate_access_token

    def tracked(**kwargs):
        reached_database.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(asgi, "_authenticate_access_token", tracked)
    path = "/ws/v1/chats/00000000-0000-0000-0000-000000000001/"
    frames = [
        {"type": "websocket.connect"},
        {
            "type": "websocket.receive",
            "text": f'{{"type": "authenticate", "access_token": {raw_token}}}',
        },
    ]
    with caplog.at_level(logging.ERROR, logger="apps.realtime.asgi"):
        result = asyncio.run(connection(path, frames))
    assert result[-1]["code"] == 4401
    assert all(item["type"] != "websocket.send" for item in result)
    assert not caplog.records
    assert not reached_database
