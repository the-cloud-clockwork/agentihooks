"""Live check that a profile check which fails before it knows its session tells the launcher that waits for it, asked of
the installed code over a report of its own. It starts no agent."""

import contextlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

THREAD, REASON = "thread-probe", "profile canary has no supported live harness ancestor"


def told() -> bool:
    """Whether the failed check of the launch's own thread ends the wait with its reason, and one of another thread
    leaves the launch pending."""
    from scripts.profiles import binding

    with TemporaryDirectory() as folder:
        report = Path(folder) / "report.json"

        def write(path: Path, data: dict[str, Any]) -> None:
            path.write_text(json.dumps(data))

        def after(thread: str) -> dict[str, Any]:
            write(report, {"state": "pending", "sandbox_launch": {"thread": THREAD}})
            with (
                patch.object(binding, "_report", write),
                patch.dict(os.environ, {binding.REPORT: str(report), "CODEX_THREAD_ID": thread}),
                patch.object(binding, "process", side_effect=ValueError(REASON)),
                patch.object(binding, "_sandbox_process", side_effect=ValueError(REASON)),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                binding.main("canary-probe")
            return json.loads(report.read_text())

        if after("thread-other")["state"] != "pending" or after(THREAD)["state"] != "failed":
            return False
        try:
            binding.wait(report, 1)
        except ValueError as exc:
            return str(exc) == REASON
    return False
