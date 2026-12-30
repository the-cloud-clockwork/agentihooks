"""The fresh session check of the queue command says no once a job no runner took counts as run, or a run one does not."""

from typing import Any

import pytest

from scripts.feature_checks import never_run_job
from scripts.swarm import fresh_proof, queue_exit

pytestmark = pytest.mark.unit


@pytest.mark.feature("merge-queue-stale-group-requeue")
def test_the_registered_never_run_job_check_passes_and_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS["never-run-job-requeues"] is never_run_job.requeues
    assert never_run_job.requeues() is True
    assert capsys.readouterr() == ("", "")


@pytest.mark.feature("merge-queue-stale-group-requeue")
@pytest.mark.parametrize("ran", [True, False], ids=["never-run-counts-as-run", "every-job-counts-as-never-run"])
def test_the_never_run_job_check_fails_once_the_rule_is_lost(monkeypatch: pytest.MonkeyPatch, ran: bool) -> None:
    def judged(job: dict[str, Any]) -> bool:
        return ran or job["name"] == queue_exit.GATE

    monkeypatch.setattr(queue_exit, "_ran", judged)
    assert never_run_job.requeues() is False
