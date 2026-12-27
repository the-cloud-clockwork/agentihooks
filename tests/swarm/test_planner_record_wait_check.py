"""The live check of the planner's record answers no once one step counts both waits or a damaged record passes."""

import pytest

from scripts import ci_test_plan
from scripts.feature_checks import planner_record_wait
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("test-planner-names-its-seconds")
def test_the_registered_check_sees_the_listing_and_the_download_as_two_steps() -> None:
    assert fresh_proof.CHECKS["planner-record-wait"] is planner_record_wait.holds
    assert planner_record_wait.holds()


@pytest.mark.feature("test-planner-names-its-seconds")
def test_the_registered_check_fails_once_one_step_counts_both(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_test_plan, "WAIT_RECORD", ci_test_plan.READ_JOBS)
    assert not planner_record_wait.holds()


@pytest.mark.feature("test-planner-names-its-seconds")
def test_the_registered_check_fails_once_a_damaged_record_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_test_plan, "_manifest", lambda _data: {"commit": "1" * 40})
    assert not planner_record_wait.holds()
