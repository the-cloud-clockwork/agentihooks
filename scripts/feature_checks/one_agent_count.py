"""Live check that the home page, the Hives table and the hive list show one agent count for every live hive, all three
read from one reading of the store."""

import contextlib
import io
import re
import time
from functools import cache
from typing import Any
from unittest.mock import patch

ROW = re.compile(r"^(\S+)\t.*\tagents=(\d+)\t", re.MULTILINE)


def listed() -> dict[str, int]:
    """The agent count the hive list prints for each hive, by hive id."""
    from scripts.hive import cli

    shown = io.StringIO()
    with contextlib.redirect_stdout(shown), patch.object(cli, "_local_agents", return_value={}):
        cli._list()  # pyright: ignore[reportPrivateUsage]
    return {hive: int(count) for hive, count in ROW.findall(shown.getvalue())}


def equal() -> bool:
    """Whether every live hive has the same count in all three places, and a live hive names its open sessions."""
    from scripts.hive import headroom, registry
    from scripts.swarm.store import RedisStore, connect
    from scripts.swarm_ledger.api import hives, monitor

    store: Any = connect()
    now_ms = int(time.time() * 1000)
    readings = {str(hive["id"]): headroom.read(store.redis, hive["id"], now_ms) for hive in registry.hives(store.redis)}
    agents = cache(lambda slug: store_agents(store, slug))
    store_agents = RedisStore.agents

    def read(redis: object, hive: str, now: int) -> dict[str, Any] | None:
        return readings.get(hive)

    with (
        patch.object(headroom, "read", read),
        patch.object(RedisStore, "agents", lambda _, slug: agents(slug)),
    ):
        found = registry.hives(store.redis)
        live = [hive for hive in found if registry.live(hive, now_ms)]
        home = {hive: sum(counts.values()) for hive, _, counts in monitor.seats(store, found, live, readings)}
        table = {row["id"]: row["agents"] for row in hives.view(store, now_ms)}
        printed = listed()
    named = any((readings.get(hive["id"]) or {}).get("sessions") for hive in live)
    return named and all(home[hive["id"]] == table[hive["id"]] == printed[hive["id"]] for hive in live)
