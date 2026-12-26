"""Live check that the installed set command stores the lane weights and an intent line and refuses broken weights, over
one swarm held in memory that was stored before the setting."""

import argparse
import io
import json
from contextlib import redirect_stdout
from typing import Any
from unittest.mock import Mock, patch

SLUG = "probe"
OLD = {"slug": SLUG, "repo": "/probe", "max_eng": "1", "max_ci": "1", "state": "running"}


class _Held:
    """The hashes of one swarm, with the four commands a set of the lane settings asks for."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(key, {}).update(mapping)

    def get(self, key: str) -> None:
        return None


def stored() -> bool:
    """Whether the old swarm reads the default, a set asks who calls and reads back, and 50, 20, 20 changes nothing."""
    from scripts.swarm import cli, lane_settings
    from scripts.swarm.store import RedisStore, SwarmError

    store: Any = RedisStore(_Held())
    store.redis.hset(store.key(SLUG, "config"), OLD)

    def held() -> tuple[list[int], dict[int, str]]:
        config = store.config(SLUG)
        return config.lane_weights, config.lane_intents

    def asked(*pairs: str) -> dict[str, Any]:
        said = io.StringIO()
        with redirect_stdout(said):
            cli.cmd_set(store, argparse.Namespace(slug=SLUG, name="", pairs=list(pairs)))
        return json.loads(said.getvalue())

    before, caller = held(), Mock(return_value="operator")
    with patch.object(cli, "_master_or_operator", caller), patch.object(cli, "LedgerClient", Mock()):
        reply = asked("lane-weights=50,30,20", "lane-2-intent=probe line")
        try:
            asked("lane-weights=50,20,20")
        except SwarmError as refused:
            reason = str(refused)
        else:
            return False
    answered = (reply["lane_weights"], reply["lane_intents"]) == ([50, 30, 20], {"2": "probe line"})
    kept = before == ([60, 20, 20], {}) and held() == ([50, 30, 20], {2: "probe line"})
    return answered and kept and reason == lane_settings.BAD_WEIGHTS and caller.call_count == 3
