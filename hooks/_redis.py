"""The client at REDIS_URL and the key names that carry this installation.

No hook takes the client: hooks keep their state in files (hooks.state_file). scripts.swarm.store.shared_client takes it
while the swarm's records are switched off, the status check shows whether it answers, and the scheduler names its
entries with redis_key.
"""

import os
from typing import Any

_redis_client: Any = None
_redis_checked = False

_KEY_PREFIX: str = os.getenv("REDIS_KEY_PREFIX", "agenticore")
_installations: dict[str, str] = {}


def get_redis() -> Any:
    """Return a ``redis.Redis`` client or ``None`` if unavailable.

    Lazily connects on first call.  Returns ``None`` when ``REDIS_URL`` is
    unset or when the connection cannot be established.

    A KeyboardInterrupt during connect counts as a connection failure and falls back to in memory mode.
    """
    global _redis_client, _redis_checked

    if _redis_checked:
        return _redis_client

    _redis_checked = True
    url = os.getenv("REDIS_URL")
    if not url:
        return None

    try:
        import redis as redis_lib

        from scripts.storage import redis_backend

        redis_backend.adopt()

        timeout = float(os.getenv("REDIS_SOCKET_TIMEOUT", "5.0"))
        _redis_client = redis_lib.Redis.from_url(
            url,
            decode_responses=True,
            socket_timeout=timeout,
            socket_connect_timeout=timeout,
        )
        _redis_client.ping()  # fail-fast on bad URL
    except (KeyboardInterrupt, Exception):
        _redis_client = None

    return _redis_client


def redis_key(type_name: str, id_value: str) -> str:
    """Build a Redis key namespaced by prefix and installation.

    Example::

        redis_key("pos:transcript", "abc") -> "agenticore:inst-<32 hex>:pos:transcript:abc"
    """
    from pathlib import Path

    from hooks.config import AGENTIHOOKS_HOME
    from scripts.swarm_v2.keyspace import installation

    home = str(AGENTIHOOKS_HOME)
    if home not in _installations:
        _installations[home] = installation(Path(home)).installation_id
    return f"{_KEY_PREFIX}:{_installations[home]}:{type_name}:{id_value}"
