"""The live check of the test planner's processes answers no once the planner reads every file itself or loses one."""

import pytest

from scripts import dep_ahead, dep_names
from scripts.feature_checks import planner_reads_ahead
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_registered_check_sees_the_files_read_beside_the_planner() -> None:
    assert fresh_proof.CHECKS["planner-reads-ahead"] is planner_reads_ahead.holds
    assert planner_reads_ahead.holds()


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_registered_check_fails_once_the_planner_reads_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dep_ahead.Ahead, "start", lambda _self, _texts: None)
    assert not planner_reads_ahead.holds()


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_registered_check_fails_once_a_file_read_beside_the_planner_names_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty = dep_names.read("")
    take = dep_ahead.Ahead.take

    def emptied(self: dep_ahead.Ahead[dep_names.Module], name: str) -> dict[str, dep_names.Module | None]:
        return dict.fromkeys(take(self, name), empty)

    monkeypatch.setattr(dep_ahead.Ahead, "take", emptied)
    assert not planner_reads_ahead.holds()
