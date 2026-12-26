import pytest

from scripts.ci_lab import requirements
from scripts.swarm import fresh_proof

CHECK = "lab-job-memory-charge"


@pytest.mark.feature("lab-job-memory-charge-check")
@pytest.mark.parametrize("whole", [False, True])
def test_the_check_fails_once_a_semgrep_unit_is_charged_a_whole_worker(
    monkeypatch: pytest.MonkeyPatch, whole: bool
) -> None:
    if whole:
        monkeypatch.setitem(requirements.JOB_MEMORY, ("static", "semgrep"), 3 * requirements.GIB)
    assert fresh_proof.CHECKS[CHECK]() is not whole
