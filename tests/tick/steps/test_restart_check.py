"""The restart check tick step registers with its group, lane, feature and ports, and hands its pass to the check."""

from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import restart_check
from scripts.tick import registry
from scripts.tick.steps import report


@pytest.mark.feature("workstation-restart-check")
def test_restart_check() -> None:
    """The restart check step registers in group wrapper events on the slow lane with its feature and ports."""
    import_module("scripts.tick.steps.report")
    found = {step.name: step for step in registry.steps()}["restart check"]
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper events",
        "slow",
        "workstation-restart-check",
        frozenset({"ledger"}),
    )


@pytest.mark.feature("workstation-restart-check")
def test_the_step_hands_its_pass_to_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """The body gives the check the swarm, its config, store, ledger and clock and returns its lines."""
    seen: list[tuple[Any, ...]] = []

    def run(*args: Any) -> list[str]:
        seen.append(args)
        return ["read"]

    def call(step: Any, *args: Any) -> Any:
        return step(*args)

    monkeypatch.setattr(restart_check, "run", run)
    state = {name: SimpleNamespace() for name in ("config", "store", "ledger")}
    tick = SimpleNamespace(now_ms=lambda: 42, skip_refused=call)
    assert report._restart_check(tick, {**state, "slug": "sw"}.__getitem__) == ["read"]
    assert seen == [("sw", state["config"], state["store"], state["ledger"], 42)]
