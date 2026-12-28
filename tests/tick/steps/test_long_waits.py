"""The long waits tick step registers with its group, lane, feature and ports."""

from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import long_wait
from scripts.tick import registry
from scripts.tick.steps import report


@pytest.mark.feature("tick-long-waits")
def test_long_waits() -> None:
    """The long waits step registers in group wrapper events on the slow lane with its feature and ports."""
    import_module("scripts.tick.steps.report")
    found = {step.name: step for step in registry.steps()}["long waits"]
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper events",
        "slow",
        "tick-long-waits",
        frozenset({"inbox", "ledger"}),
    )


@pytest.mark.feature("tick-long-waits")
def test_long_waits_judges_the_rows_and_the_view_of_the_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """The body hands the pass its store, ledger, task rows, inbox, view and clock and returns its lines."""
    seen: list[long_wait.Pass] = []

    def run(work: long_wait.Pass) -> list[str]:
        seen.append(work)
        return ["logged"]

    def call(step: Any, *args: Any) -> Any:
        return step(*args)

    monkeypatch.setattr(long_wait, "run", run)
    state = {name: SimpleNamespace(redis=None) for name in ("store", "ledger", "rows", "inbox", "view", "agents")}
    tick, gates = SimpleNamespace(now_ms=lambda: 42, skip_refused=call), {"long-wait": "enforce"}
    state["config"] = SimpleNamespace(gates=gates)
    assert report._long_waits(tick, {**state, "slug": "sw"}.__getitem__) == ["logged"]
    [work] = seen
    assert (work.store, work.slug, work.ledger, work.now_ms) == (state["store"], "sw", state["ledger"], 42)
    assert (work.reads.rows, work.reads.inbox, work.reads.github) == (state["rows"], state["inbox"], state["view"])
    assert work.agents is state["agents"] and work.gates is gates
