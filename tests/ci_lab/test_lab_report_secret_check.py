"""The fresh session check of the served unit reports answers no when a secret cuts a report or is shown."""

from collections.abc import Callable

import pytest

from hooks.secrets import redact
from scripts.ci_lab import unit_reports
from scripts.feature_checks import lab_report_secret
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _redacted_as_one_text(text: str) -> str:
    return redact(text, mode="strict")


def _shown(text: str) -> str:
    return text


@pytest.mark.feature("lab-check-lists-failed-units")
def test_the_registered_check_passes_on_the_installed_reader() -> None:
    assert fresh_proof.CHECKS["lab-report-secret-whole"] is lab_report_secret.whole
    assert lab_report_secret.whole() is True


@pytest.mark.feature("lab-check-lists-failed-units")
@pytest.mark.parametrize("reader", [_redacted_as_one_text, _shown])
def test_the_check_fails_on_a_report_cut_at_its_secret_or_served_with_it(
    monkeypatch: pytest.MonkeyPatch, reader: Callable[[str], str]
) -> None:
    monkeypatch.setattr(unit_reports, "_clean_json", reader)
    assert lab_report_secret.whole() is False
