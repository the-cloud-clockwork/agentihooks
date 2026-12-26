"""The live check of carried reports answers no once a reused test loses its report or the commit it was made on."""

from pathlib import Path

import pytest

from scripts import dep_manifest, reused_coverage
from scripts.feature_checks import gate_reports_carried
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("reused-tests-keep-their-reports")
def test_the_registered_check_sees_a_report_carried_through_two_gates() -> None:
    assert fresh_proof.CHECKS["gate-reports-carried"] is gate_reports_carried.carried
    assert gate_reports_carried.carried()


@pytest.mark.feature("reused-tests-keep-their-reports")
def test_the_registered_check_fails_once_the_reports_are_left_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(source: Path, out: Path, tests: set[str], commit: str) -> int:
        out.mkdir()
        return 0

    monkeypatch.setattr(reused_coverage, "keep_reports", nothing)
    assert not gate_reports_carried.carried()


@pytest.mark.feature("reused-tests-keep-their-reports")
def test_the_registered_check_fails_once_the_record_forgets_the_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dep_manifest, "_origins", lambda carried: {})
    assert not gate_reports_carried.carried()
