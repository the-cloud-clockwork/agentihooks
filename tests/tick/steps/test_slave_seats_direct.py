from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import tick
from scripts.tick.steps import masters

pytestmark = pytest.mark.unit


def test_slave_seats_calls_slave_seats_run_with_the_pass_state(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []

    def fake_run(slug: str, config: Any, store: Any, runtime: Any, doc: dict, now_ms: int) -> list[str]:
        calls.append((slug, config, store, runtime, doc, now_ms))
        return ["placed slave x"]

    monkeypatch.setattr("scripts.swarm_v2.slave_seats.run", fake_run)
    state = {
        "slug": "sw",
        "config": SimpleNamespace(state="running"),
        "store": SimpleNamespace(),
        "runtime": SimpleNamespace(),
        "doc": {"tasks": []},
        "now_ms": 999,
    }
    result = masters._slave_seats(tick, state.__getitem__)
    assert result == ["placed slave x"]
    assert calls == [(state["slug"], state["config"], state["store"], state["runtime"], state["doc"], state["now_ms"])]


def test_slave_seats_returns_the_skip_message_when_the_ledger_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(slug: str, config: Any, store: Any, runtime: Any, doc: dict, now_ms: int) -> list[str]:
        raise tick.LedgerRefused("locked")

    monkeypatch.setattr("scripts.swarm_v2.slave_seats.run", fake_run)
    state = {
        "slug": "sw",
        "config": SimpleNamespace(state="running"),
        "store": SimpleNamespace(),
        "runtime": SimpleNamespace(),
        "doc": {},
        "now_ms": 1,
    }
    result = masters._slave_seats(tick, state.__getitem__)
    assert len(result) == 1
    assert "the ledger refused its write" in result[0]
