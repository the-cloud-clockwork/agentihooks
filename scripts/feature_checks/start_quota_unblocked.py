"""Live check that a hive start neither waits for a quota probe nor looks the live masters up twice, asked of the
installed code with a made up account and a probe that asks no provider."""

import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

WAIT_S = 5.0


def _read_during_probe() -> bool:
    from scripts import claude_quota_balancer as balancer

    ended: list[bool] = []
    readers: list[Thread] = []
    with tempfile.TemporaryDirectory() as home:
        cache = Path(home) / "claude-router-cache.json"
        cache.write_text("{}")

        def probe(credentials: list[balancer.Credential], *_: object) -> list[balancer.ProbeResult]:
            reader = Thread(target=balancer.cached_observations, kwargs={"cache_file": cache}, daemon=True)
            reader.start()
            readers.append(reader)
            reader.join(WAIT_S)
            ended.append(not reader.is_alive())
            week = balancer.QuotaWindow(50)
            return [balancer.ProbeResult(each.account, "allowed", "NORMAL", None, week, week) for each in credentials]

        with patch.object(balancer, "probe_credentials", probe):
            try:
                balancer.collect_results(
                    [balancer.Credential("AH_CC_TOKEN_probe", "")], refresh=True, environ={}, cache_file=cache
                )
            finally:
                for reader in readers:
                    reader.join()
    return ended == [True]


def _asked_together() -> bool:
    from scripts.hub import admission_keys
    from scripts.routing import master_account
    from scripts.swarm import capacity, store

    looked: list[int] = []
    asked: list[int] = []

    def live(_: object) -> tuple[master_account.MasterAccount, ...]:
        looked.append(1)
        return ()

    def run_as_one(body: Callable[[], Any], *_: object) -> Any:
        asked.append(1)
        return body()

    def slugs() -> list[str]:
        return []

    swarm = SimpleNamespace(redis=SimpleNamespace(run_as_one=run_as_one), slugs=slugs)
    with (
        patch.object(store, "connect", return_value=swarm),
        patch.object(admission_keys, "accounts", return_value=[]),
        patch.object(master_account, "_live", live),
        patch.object(cast(Any, capacity), "_claude", return_value=[]),
        patch.object(cast(Any, capacity), "_codex", return_value=[]),
    ):
        capacity.worker_accounts({}, 0.0, refresh=False)
    return (looked, asked) == ([1], [1])


def kept() -> bool:
    """Whether a reader of the kept quota readings ends while a probe runs, and a start asks for its quota rows in one
    round with one look at the live masters."""
    return _read_during_probe() and _asked_together()


if __name__ == "__main__":
    sys.exit(0 if kept() else 1)
