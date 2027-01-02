"""The registered session check of the master loop's ended reports turns red once the step cannot read one."""

from collections.abc import Callable
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import master_loop_ended_reports
from scripts.swarm import fresh_proof, master_loop, stall_watch

NAME = "master-loop-ended-reports"


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_ended_report_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS[NAME] is master_loop_ended_reports.reads_ended
    assert fresh_proof.CHECKS[NAME]()


def _hget_alone(snap: master_loop.Snapshot) -> Callable[[Any], bool]:
    probe = SimpleNamespace(store=SimpleNamespace(redis=SimpleNamespace(hget=snap.hget)), now_ms=snap.now_ms)
    return lambda agent: bool(stall_watch._hive_live(probe, agent))  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_ended_report_check_rejects_a_snapshot_without_the_ended_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_loop, "_hive", _hget_alone)
    assert not fresh_proof.CHECKS[NAME]()


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_ended_report_check_rejects_a_step_that_never_asks_for_the_ended_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(import_module("scripts.tick.steps.master_loop"), "_get", lambda *args: None)
    assert not fresh_proof.CHECKS[NAME]()


@pytest.mark.feature("master-loop-seat-inbox")
@pytest.mark.parametrize("live", [True, False])
def test_the_ended_report_check_rejects_an_owner_judged_without_its_report(
    monkeypatch: pytest.MonkeyPatch, live: bool
) -> None:
    monkeypatch.setattr(stall_watch, "_hive_live", lambda watch, agent: live)
    assert not fresh_proof.CHECKS[NAME]()
