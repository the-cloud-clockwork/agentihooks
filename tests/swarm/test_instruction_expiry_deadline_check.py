from importlib import import_module
from typing import Any

import pytest

from scripts.feature_checks import instruction_expiry_deadline
from scripts.swarm import fresh_proof
from scripts.tick import registry
from scripts.tick.adapters.fakes import FakeHost
from scripts.tick.steps import host


def step() -> Any:
    import_module("scripts.tick.steps.instruction_expiry")
    return next(item for item in registry.steps() if item.name == "instruction expiry")


@pytest.mark.feature("instruction-expiry")
def test_the_expiry_deadline_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["instruction-expiry-deadline"] is instruction_expiry_deadline.holds
    assert fresh_proof.CHECKS["instruction-expiry-deadline"]()


@pytest.mark.feature("instruction-expiry")
def test_the_expiry_deadline_check_rejects_the_original_held_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    expiry = import_module("scripts.tick.steps.instruction_expiry")
    monkeypatch.setattr(step(), "call", host.held(expiry._instruction_expiry))
    assert not fresh_proof.CHECKS["instruction-expiry-deadline"]()


@pytest.mark.feature("instruction-expiry")
def test_the_expiry_deadline_check_rejects_swallowed_real_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    registered = step()
    call = registered.call

    def silent(tick: Any, get: Any) -> Any:
        found = call(tick, get)
        get("box").clear()
        return found

    monkeypatch.setattr(registered, "call", silent)
    assert not fresh_proof.CHECKS["instruction-expiry-deadline"]()


@pytest.mark.feature("instruction-expiry")
def test_the_expiry_deadline_check_rejects_lost_next_run_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeHost, "run", lambda *args, **kwargs: None)
    assert not fresh_proof.CHECKS["instruction-expiry-deadline"]()
