"""Live check that the home page, the Hives table and the hive list show one agent count for every live hive, all three
read from one reading of the store."""

import contextlib
import io
import re
import time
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
    from scripts.hive import cli, fold, headroom, registry
    from scripts.swarm import store as stores
    from scripts.swarm_ledger.api import hives, monitor

    redis = stores.redis_client()
    store: Any = stores.RedisStore(redis)
    now_ms = int(time.time() * 1000)
    measured: Any = getattr(headroom, "read")
    found = registry.hives(redis)
    readings: dict[str, Any] = {hive["id"]: measured(redis, hive["id"], now_ms) for hive in found}
    agents: dict[str, list[Any]] = {slug: store.agents(slug) for slug in store.slugs()}

    def read(_: object, hive: str, now: int) -> Any:
        return readings.get(hive)

    def recorded(_: object, slug: str) -> list[Any]:
        return agents.get(slug, [])

    with (
        patch.object(headroom, "read", read),
        patch.object(stores.RedisStore, "agents", recorded),
        patch.object(cli, "redis_client", return_value=redis),
    ):
        live = [hive for hive in found if registry.live(hive, now_ms)]
        home = {hive: sum(counts.values()) for hive, _, counts in monitor.seats(store, found, live, readings)}
        table = {row["id"]: row["agents"] for row in hives.view(store, now_ms)}
        printed = listed()
    named = any(readings[hive["id"]] and readings[hive["id"]].get("sessions") for hive in live)
    inside = fold.owners(redis, found)
    hosts = {inside.get(hive, hive) for hive in (str(record["id"]) for record in live)}
    return named and all(home[hive] == table[hive] == printed[hive] for hive in hosts)
