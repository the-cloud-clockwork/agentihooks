"""Live check that the wait of a whole proof for the gate goes on after a read that GitHub's rate limit refused and after
an answer it can not read, played with a made up GitHub and clock."""

import io
import subprocess
from contextlib import redirect_stdout
from typing import Any
from unittest.mock import Mock, patch

PAUSE_S = 900
GATE = {"id": 7, "status": "in_progress", "html_url": "the gate"}


def outlives() -> bool:
    """Whether the proof starts only once the gate ended its parts, whatever the reads before answered."""
    from scripts import ci_gate_wait

    clock = [0.0]
    limited = subprocess.CalledProcessError(1, "gh", stderr="API rate limit exceeded")
    unreadable = [limited, ValueError("no JSON"), KeyError("workflow_runs")]
    answers: list[Any] = [*unreadable, [GATE], [GATE]]
    parts = [[{"name": "unit (1)", "status": status}] for status in ("in_progress", "completed")]

    def runs(_repository: str) -> Any:
        answer = answers.pop(0)
        if answer is limited:
            clock[0] += PAUSE_S
        if isinstance(answer, Exception):
            raise answer
        return answer

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    said = io.StringIO()
    played = Mock(monotonic=lambda: clock[0], sleep=sleep, strftime=Mock(return_value="00:00:00"))
    with (
        patch.object(ci_gate_wait, "time", played),
        patch.object(ci_gate_wait, "gate_runs", runs),
        patch.object(ci_gate_wait, "read_jobs", Mock(side_effect=parts)),
        redirect_stdout(said),
    ):
        try:
            ci_gate_wait.wait("o/r", 60)
        except (subprocess.SubprocessError, ValueError, KeyError):
            return False
    lines = said.getvalue().splitlines()
    asked_again = all("GitHub did not name the running gates" in line for line in lines[: len(unreadable)])
    return not answers and asked_again and lines[-1].startswith("::notice") and len(lines) == len(unreadable) + 2
