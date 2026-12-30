"""Live check that the installed shard check names a test leg cut at its time limit and leaves a leg with a failed test
unnamed, asked over two made up legs and a workflow file of its own, since an installed package holds none."""

import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

WORKFLOW = "jobs:\n  unit:\n    steps:\n      - name: Run tests\n        timeout-minutes: 2\n"
CUT = "unit (3.12, 1)"
FAILED = "unit (3.12, 2)"


def _leg(name: str, ended: str) -> dict[str, Any]:
    """A failed leg whose test step started at midnight and ended at ``ended``."""
    times = {"started_at": "2026-12-28T00:00:00Z", "completed_at": f"2026-12-28T{ended}Z"}
    step = {"name": "Run tests", "conclusion": "failure", **times}
    return {"name": name, "status": "completed", "conclusion": "failure", "steps": [step]}


def _said() -> tuple[list[str], str]:
    """The error lines the shard check prints and the reason it ends with, for a leg cut at two minutes and one that
    failed after one."""
    from scripts import ci_gate_shards

    jobs = [_leg(CUT, "00:02:07"), _leg(FAILED, "00:01:00")]
    printed = io.StringIO()
    reason = ""
    with (
        TemporaryDirectory() as folder,
        patch.object(ci_gate_shards, "WORKFLOW", Path(folder, "test.yml")),
        patch.object(ci_gate_shards, "read_jobs", return_value=jobs),
        patch.object(ci_gate_shards.rate_limit, "deadline", None),
        redirect_stdout(printed),
        redirect_stderr(io.StringIO()),
    ):
        ci_gate_shards.WORKFLOW.write_text(WORKFLOW)
        try:
            ci_gate_shards.watch("org/repo", "1", "1", [1, 2], recover=False)
        except RuntimeError as red:
            reason = str(red)
    return [line for line in printed.getvalue().splitlines() if line.startswith("::error")], reason


def named() -> bool:
    """Whether only the cut leg is named as cut, in the error lines and in the reason, while both legs stay red."""
    lines, reason = _said()
    named_cut = f"{CUT} was cut by its time limit"
    return (
        len(lines) == 1
        and named_cut in lines[0]
        and named_cut in reason
        and FAILED in reason
        and f"{FAILED} was cut" not in reason
    )
