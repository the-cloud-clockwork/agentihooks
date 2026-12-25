"""The fresh session check of the agreement report answers no on a report that reads small pages or one run at a time."""

import pytest

from scripts.ci_lab import shadow_report
from scripts.feature_checks import lab_report_reads
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("lab-queue-report-event-scope")
def test_the_registered_check_passes_on_the_installed_report() -> None:
    assert fresh_proof.CHECKS["lab-report-large-pages"] is lab_report_reads.quick
    assert lab_report_reads.quick() is True


@pytest.mark.feature("lab-queue-report-event-scope")
@pytest.mark.parametrize(("setting", "value"), [("LARGE_JOB_PAGE", 10), ("RUNS_AT_ONCE", 1), ("PAGES", 1)])
def test_the_check_fails_on_small_pages_runs_read_in_turn_or_jobs_left_out(
    monkeypatch: pytest.MonkeyPatch, setting: str, value: int
) -> None:
    monkeypatch.setattr(lab_report_reads, "WITHIN_S", 0.2)
    monkeypatch.setattr(shadow_report, setting, value)
    assert lab_report_reads.quick() is False
