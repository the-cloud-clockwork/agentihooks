"""The fresh session check that a launch on a stored login goes on when its profile report file is gone."""

import json
from pathlib import Path

import pytest

from scripts.feature_checks import missing_profile_report
from scripts.profiles import binding
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("claude-ai-manual-launch-rehome-evidence-guard")
def test_the_registered_check_holds_on_the_launch_as_it_is() -> None:
    assert fresh_proof.CHECKS["missing-profile-report"] is missing_profile_report.launches
    assert missing_profile_report.launches() is True


@pytest.mark.feature("claude-ai-manual-launch-rehome-evidence-guard")
def test_the_check_fails_once_a_broken_report_counts_as_none(monkeypatch: pytest.MonkeyPatch) -> None:
    pending = binding.pending

    def lenient(report: Path) -> bool:
        try:
            return pending(report)
        except json.JSONDecodeError:
            return False

    monkeypatch.setattr(binding, "pending", lenient)
    assert missing_profile_report.launches() is False


@pytest.mark.feature("claude-ai-manual-launch-rehome-evidence-guard")
def test_the_check_fails_once_a_missing_report_goes_unnamed(monkeypatch: pytest.MonkeyPatch) -> None:
    pending = binding.pending

    def silent(report: Path) -> bool:
        return report.is_file() and pending(report)

    monkeypatch.setattr(binding, "pending", silent)
    assert missing_profile_report.launches() is False
