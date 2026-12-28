"""The fresh session check that a profile check failing early tells the launcher that waits for it."""

from collections.abc import Mapping

import pytest

from scripts.feature_checks import failed_check_report
from scripts.profiles import binding
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("launch-canary-fails-on-early-check-failure")
def test_the_registered_check_holds_on_the_profile_check_as_it_is() -> None:
    assert fresh_proof.CHECKS["failed-check-report"] is failed_check_report.told
    assert failed_check_report.told() is True


@pytest.mark.feature("launch-canary-fails-on-early-check-failure")
def test_the_check_fails_once_a_failed_check_keeps_its_reason_to_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(environ: Mapping[str, str], reason: str) -> None:
        return None

    monkeypatch.setattr(binding, "refuse_launch", silent)
    assert failed_check_report.told() is False


@pytest.mark.feature("launch-canary-fails-on-early-check-failure")
def test_the_check_fails_once_another_thread_ends_the_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(binding, "_another_thread", lambda report: False)
    assert failed_check_report.told() is False
