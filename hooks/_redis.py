"""The key names that carry this installation; the scheduler names its entries with redis_key."""

import os

_KEY_PREFIX: str = os.getenv("REDIS_KEY_PREFIX", "agenticore")
_installations: dict[str, str] = {}


def redis_key(type_name: str, id_value: str) -> str:
    """Build a store key namespaced by prefix and installation.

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
