from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import claude_quota_balancer as balancer
from scripts.swarm import capacity


@pytest.mark.parametrize(
    ("week_used", "expected_cap"),
    [(10, 12), (50, 12), (80, 12), (93, 12), (97, 0)],
)
@pytest.mark.feature("worker-cap-exhaustion")
def test_worker_caps_run_to_the_ceiling_until_the_five_hour_window_is_exhausted(
    monkeypatch: pytest.MonkeyPatch, week_used: int, expected_cap: int
) -> None:
    result = balancer.ProbeResult(
        "a", "allowed", "NORMAL", 100 - week_used, balancer.QuotaWindow(used=0), balancer.QuotaWindow(used=week_used)
    )
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([], "cached"))
    monkeypatch.setattr(balancer, "cached_observations", lambda **kw: [(100, result)])
    monkeypatch.setattr(capacity.account_sessions, "sessions_by_account", lambda **_: {})
    monkeypatch.setattr(capacity.account_sessions, "codex_sessions_by_account", lambda: {})
    monkeypatch.setattr(capacity.codex_router, "accounts", lambda env: [])
    (row,) = capacity.worker_accounts({"AH_CC_TOKEN_a": "fake"}, 100)
    assert (row.cap, row.five_left, row.week_left) == (expected_cap, 100, 100 - week_used)
    assert row.state == ("CLOSED" if expected_cap == 0 else "DRAIN" if week_used >= 90 else "OPEN")


def _start_rows(monkeypatch: pytest.MonkeyPatch, connect: Callable[..., Any]) -> tuple[list[str], list[str]]:
    from scripts.hub import admission_keys
    from scripts.routing import master_account
    from scripts.swarm import store

    looked: list[str] = []

    def live(environ: object) -> tuple[master_account.MasterAccount, ...]:
        looked.append("live")
        return (master_account.MasterAccount("claude", "b"),)

    def none(*_: object, **__: object) -> list[capacity.Account]:
        return []

    def rows(*_: object, **__: object) -> list[capacity.Account]:
        return [capacity.Account("claude", "a", "room", 0, 50.0, 50.0)]

    def keys(_: object, slugs: list[str]) -> list[str]:
        return [f"key-of-{slug}" for slug in slugs]

    monkeypatch.setattr(master_account, "_live", live)
    monkeypatch.setattr(capacity, "_claude", rows)
    monkeypatch.setattr(capacity, "_codex", none)
    monkeypatch.setattr(admission_keys, "accounts", keys)
    monkeypatch.setattr(store, "connect", connect)
    return looked, [row.name or "" for row in capacity.worker_accounts({}, 100, refresh=False)]


@pytest.mark.feature("hive-start-quota-one-read")
def test_the_quota_rows_of_a_hive_start_are_asked_for_together(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[list[str], bool]] = []

    def run_as_one(body: Callable[[], Any], keys: list[str], checked: bool) -> Any:
        asked.append((list(keys), checked))
        return body()

    swarm = SimpleNamespace(redis=SimpleNamespace(run_as_one=run_as_one), slugs=lambda: ["rig"])

    looked, rows = _start_rows(monkeypatch, lambda *_: swarm)

    assert rows == ["a"]
    assert asked == [(["key-of-rig"], False)]
    assert looked == ["live"]


@pytest.mark.feature("hive-start-quota-one-read")
def test_a_hive_start_still_reads_its_quota_rows_when_the_store_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm.store import Unreachable

    def gone(*_: object) -> None:
        raise Unreachable("no store")

    looked, rows = _start_rows(monkeypatch, gone)

    assert rows == ["a"]
    assert looked == ["live"]
