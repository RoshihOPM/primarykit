"""ASGI WebSocket adapter is opt-in and has no mandatory Redis/broker dependency."""

from apps.core.module_registry import EnvSetting, Module

MODULE = Module(
    name="realtime",
    requires=("users",),
    optional=("chat",),
    priority=86,
    env_settings=(
        EnvSetting("REALTIME_ENABLED", "bool", False),
        EnvSetting("REALTIME_ALLOWED_ORIGINS", "list", ()),
        # Per-process caps; a non-positive connection cap rejects every socket.
        EnvSetting("REALTIME_MAX_CONNECTIONS", "int", 200),
        EnvSetting("REALTIME_MAX_CONNECTIONS_PER_USER", "int", 5),
        EnvSetting("REALTIME_DB_THREADS", "int", 4),
    ),
)
