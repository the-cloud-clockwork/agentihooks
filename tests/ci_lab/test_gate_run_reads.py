"""A read of GitHub's gate run that raised is no verdict: the lab reads the run again after a pause and names the
error in its log, since one failed read completed the required gate of a promotion red for good."""

from concurrent.futures import wait
from itertools import count
from typing import cast

import pytest

from scripts.ci_lab import github_gate

pytestmark = pytest.mark.unit

HEAD = "a" * 40
KEY = ("org/repo", HEAD, ("unit",))


@pytest.mark.feature("lab-posts-gate-required")
def test_a_read_of_the_gate_run_that_raised_is_read_again_and_is_never_a_verdict(
    capsys: pytest.CaptureFixture[str],
) -> None:
    answers: list[Exception | dict[str, str]] = [OSError("HTTP 502"), {"unit": "success", "_run": "run"}]

    def reader(repo: str, head: str, names: tuple[str, ...]) -> dict[str, str]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    passes = count(0.0, 15.0)
    background = github_gate.Background(cast("github_gate.Reader", reader), clock=lambda: next(passes))
    assert background(*KEY) is None
    wait([background.pending[KEY][1]])
    assert background(*KEY) is None
    assert KEY not in background.pending
    assert f"the read of the gate run of {HEAD} raised OSError('HTTP 502')" in capsys.readouterr().out
    assert background(*KEY) is None
    wait([background.pending[KEY][1]])
    assert background(*KEY) == {"unit": "success", "_run": "run"}
    assert KEY not in background.pending
