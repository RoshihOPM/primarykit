# Private chat and optional WebSocket transport (#50)

**Language:** English · [Русский](../chat-realtime.md) · [Docs index](README.md)

`chat` provides private 1:1 conversations via authenticated HTTP. `realtime` is an optional ASGI WebSocket adapter using PostgreSQL for event sequencing/replay. Neither installs Redis, RabbitMQ or Channels.

## Setup

```bash
uv run python scripts/new_project.py ../chat-api --name chat-api --apps chat realtime organizations storage
cd ../chat-api
uv run python manage.py makemigrations users organizations storage chat
uv run python manage.py migrate
```

Enable WebSockets only in an ASGI client deployment with `REALTIME_ENABLED=true` and an exact `REALTIME_ALLOWED_ORIGINS=https://frontend.example.com`. Configure an ASGI server and reverse proxy that supports WSS. Never expose JWT credentials through WS query parameters.

## Authenticated HTTP paths

- `GET/POST /api/v1/chats/` lists/creates an authorized two-person conversation, with `recipient_id` and optional `organization_id`.
- `GET /api/v1/chats/{id}/` gives accessible metadata and read cursors.
- `GET /api/v1/chats/{id}/messages/?after=0&limit=50` gives ascending sequence and a reconnect cursor.
- `POST /api/v1/chats/{id}/messages/` takes `body` and optional scoped `attachment_id`.
- `POST /api/v1/chats/{id}/read/` advances a monotonic read cursor.
- `GET /api/v1/chats/{id}/messages/{message_id}/attachment/` authorizes an optional Storage download.

Verified active users must be participants. Tenant dialogues require both participants to be active members of the same organization. Staff/superuser does not bypass membership. Attachments must be owned in the same scope.

## WebSocket contract

Connect to `/ws/v1/chats/{dialogue_uuid}/?after=0`. After accept, within five seconds send an authentication frame with `{"type":"authenticate","access_token":"JWT_ACCESS"}`. Success responds with `{"type":"ready","after":0}` followed by sequenced message events; write messages through HTTP. On reconnect resume using `after`, deduplicating by dialogue and sequence.

Every poll rechecks that the account is active, still a participant, and that the token's revoke claim still matches, so an open socket is closed on the next poll after a password change.

**Logout and "log out everywhere" do not close open sockets.** `auth/logout/` and revoking device sessions (`users/me/sessions/{id}/`, `users/me/sessions/revoke-all/`) revoke refresh tokens, but the access token's revoke claim is bound to the password, so an already authenticated socket keeps working until its access token's `exp`. Only a password change closes open sockets immediately (as do deactivating the user and losing access to the dialogue). If a client must drop the socket on logout, close it client-side and keep the access token lifetime short.

Close codes: `4400` malformed request or frame; `4401` token rejected, expired or revoked by a password change (obtain a new access token); `4403` Origin not allowed, transport disabled, or access to the dialogue lost; `4404` unknown path; `4429` per-user socket limit exceeded; `4503` per-process socket limit exceeded (reconnect with backoff); `1011` server-side failure such as an unavailable database, which is not an authentication failure. For `1011` only the exception type is logged, never the token, message body or query parameters.

## Scaling and retention

`CHAT_RETENTION_DAYS=30` is a server-side default. Expired messages are invisible and need a scheduled `python manage.py purge_expired_chat` for physical deletion. Stored file lifecycle is separate.

Limits are environment settings and apply **per ASGI server process** (counters live in process memory; workers share no state):

| Setting | Default | Meaning |
| --- | --- | --- |
| `REALTIME_MAX_CONNECTIONS` | `200` | Concurrent sockets in the process, including ones not yet authenticated; excess sockets are closed with `4503`. |
| `REALTIME_MAX_CONNECTIONS_PER_USER` | `5` | Concurrent sockets of one user in the process; excess sockets are closed with `4429`. |
| `REALTIME_DB_THREADS` | `4` | Size of the thread pool used for database reads (minimum 1). |

A limit `<= 0` rejects every connection (fail closed). With N workers a user can hold up to `N × REALTIME_MAX_CONNECTIONS_PER_USER` sockets and the deployment up to `N × REALTIME_MAX_CONNECTIONS`; enforce global limits at the edge or reverse proxy. All reads of a process go through `REALTIME_DB_THREADS` threads, each holding at most one PostgreSQL connection: that is the single-process ceiling. At the default 200 sockets this is about 100 polls/s over 4 threads; if one poll takes longer than roughly 40 ms, reads queue and events arrive late. Raise the socket limit only together with the thread count and the PostgreSQL connection budget (`workers × REALTIME_DB_THREADS`). Every read starts and ends with `close_old_connections()`, so after a PostgreSQL restart, pooler or idle timeout the connection is re-established without restarting the worker.

**Set `DB_CONN_MAX_AGE > 0` for realtime deployments.** With the default `DB_CONN_MAX_AGE=0` Django closes the connection after every read, so every poll opens a new PostgreSQL connection: at 200 sockets and a 2 s poll that is about 100 connects/s per process (TCP + TLS + authentication each time). With persistent connections the thread pool reuses its `REALTIME_DB_THREADS` connections. Keep `CONN_HEALTH_CHECKS` enabled (generated settings already set it to `True`); otherwise the first read on a thread fails after a PostgreSQL restart or a pooler idle timeout.

**Unauthenticated sockets count towards `REALTIME_MAX_CONNECTIONS`.** A slot is taken from accept and for up to the 5 s allowed for the `authenticate` frame. 200 anonymous connections renewed every 5 s (about 40 new connections/s from a single address) hold the whole per-process limit and real users get `4503`. The application has no trusted client IP and does not limit this: a **per-IP limit on concurrent and new connections at the edge or reverse proxy is required**, not optional.

Current WebSockets poll PostgreSQL about every **two seconds per connection**. Budget DB queries, auth checks, connection count and WSS/Origin controls before enabling. For high-concurrency realtime, explicitly design a pub/sub transport while preserving PostgreSQL sequence/replay and authorization.

[Detailed source reference (RU)](../chat-realtime.md).
