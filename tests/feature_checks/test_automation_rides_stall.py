import importlib
from pathlib import Path

import pytest

from scripts.feature_checks import automation_rides_stall
from scripts.packaging import automation_drill
from scripts.swarm import fresh_proof

CHECK = "automation-rides-stall"


@pytest.mark.feature("automation-only-failover")
def test_the_check_passes_and_turns_red_when_the_case_waits_no_longer_than_a_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert fresh_proof.CHECKS[CHECK]() is True
    monkeypatch.setattr(automation_drill, "SILENT_SECONDS", 3)
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("automation-only-failover")
def test_a_hive_counts_as_dead_only_after_the_longest_answer_the_drill_waits_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "integration"))
    patience = importlib.import_module("scripts.packaging.failover_patience")
    assert automation_drill.SILENT_SECONDS > patience.ANSWER_S == automation_rides_stall.LONGEST_STALL_SECONDS
