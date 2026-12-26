"""The fresh session check that a forced launch of the front door master is handed to the detached child."""

from importlib import import_module
from typing import Any

import pytest

from scripts.feature_checks import forced_master_launch
from scripts.swarm import fresh_proof, master_tick_launch
from scripts.tick.steps import masters as master_steps

MASTER_TICK_SPAWN = True
CHECK = "forced-master-launch-detached"
tick: Any = import_module("scripts.swarm.tick")


@pytest.mark.feature("forced-master-launch-detached")
def test_the_check_passes_on_the_code_that_dispatches_a_forced_launch() -> None:
    assert fresh_proof.CHECKS[CHECK] is forced_master_launch.detached
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("forced-master-launch-detached")
def test_the_check_fails_once_a_revive_launches_in_its_own_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    def in_its_thread(slug: str, config: Any, store: Any, runtime: Any, now_ms: int, drop: Any, forced: bool) -> Any:
        return tick._master(slug, config, store, runtime, now_ms, forced=forced)

    monkeypatch.setattr(master_steps, "_respawn_front", in_its_thread)
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("forced-master-launch-detached")
def test_the_check_fails_once_the_night_watch_launches_in_its_own_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    def in_its_thread(slug: str, store: Any, ledger: Any, runtime: Any, doc: Any, now_ms: int, sleeping: bool) -> Any:
        return tick._master(slug, store.config(slug), store, runtime, now_ms, forced=True)

    monkeypatch.setattr(master_steps, "_night_watch", in_its_thread)
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("forced-master-launch-detached")
def test_the_check_fails_once_the_dispatch_forgets_the_force(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = master_tick_launch.start

    def unforced(slug: str, config: Any, store: Any, runtime: Any, at: int, forced: bool = False) -> Any:
        return dispatch(slug, config, store, runtime, at)

    monkeypatch.setattr(master_tick_launch, "start", unforced)
    assert fresh_proof.CHECKS[CHECK]() is False
