from dataclasses import replace
from typing import Any

import pytest

from scripts.swarm import fresh_proof, preempt

CHECK = "preempt-spares-pushed-work"


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_the_registered_check_proves_the_installed_preemption() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_a_set_time_does_not_change_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(preempt.PUSHED_MINUTES, "0")
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
@pytest.mark.parametrize("minutes", [0, 5, 60])
def test_the_check_refuses_another_time_for_pushed_work(monkeypatch: pytest.MonkeyPatch, minutes: int) -> None:
    monkeypatch.setattr(preempt, "DEFAULT_PUSHED_MINUTES", minutes)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_the_check_refuses_an_outage_task_that_moves_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    askable: Any = getattr(preempt, "_askable")

    def judged(placement: preempt.Placement, lane: str, waiting: dict[str, Any], *rest: Any) -> bool:
        return askable(placement, lane, {**waiting, "critical": False}, *rest)

    monkeypatch.setattr(preempt, "_askable", judged)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_the_check_refuses_an_ask_for_a_task_no_hive_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    step: Any = preempt.step

    def unprobed(*args: Any) -> list[str]:
        *given, placement = args
        return step(*given, replace(placement, probe=lambda lane, task: ""))

    monkeypatch.setattr(preempt, "step", unprobed)
    assert not fresh_proof.CHECKS[CHECK]()
