import pytest

from scripts.ci_lab import requirements
from scripts.swarm import fresh_proof

CHECK = "lab-job-memory-charge"


@pytest.mark.feature("lab-job-memory-charge-check")
@pytest.mark.parametrize("heavy", [None, "semgrep", "test-count"])
def test_the_check_fails_once_a_measured_job_is_charged_a_whole_worker(
    monkeypatch: pytest.MonkeyPatch, heavy: str | None
) -> None:
    if heavy is not None:
        monkeypatch.setitem(requirements.JOB_MEMORY, ("static", heavy), 3 * requirements.GIB)
    assert fresh_proof.CHECKS[CHECK]() is (heavy is None)
