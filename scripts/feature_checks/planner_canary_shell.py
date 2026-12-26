"""Live check that a sandboxed Codex planner proves its profile when its shell loaded another profile name from the
machine's env files, and that another thread stays refused, asked of the installed code over a home and a launch record
of its own."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

THREAD = "thread-probe"


def proven() -> bool:
    """Whether the planner's own thread validates under a replaced profile name and a foreign thread does not."""
    from scripts.profiles import binding

    with TemporaryDirectory() as folder:
        home, report = Path(folder) / "codex", Path(folder) / "report.json"
        home.mkdir()
        (home / binding.PERSONAS["codex"]).write_text(binding.persona("probe\n"))
        (home.parent / "codex.sources.json").write_text("[]")
        binding.write(home, "planner", "codex")
        binding.request(report, "planner", "codex", home)
        launch = {
            **dict.fromkeys(("account", "model", "effort"), "probe"),
            "pid": 2,
            "start": 1,
            "thread": THREAD,
            "profile": "planner",
            "harness": "codex",
            "home": str(home),
            "report": str(report),
        }
        report.write_text(json.dumps({**json.loads(report.read_text()), "sandbox_launch": launch}))
        canary = binding.inspect(home, "planner", "codex")["canary"]

        def validates(thread: str) -> bool:
            shell = {
                binding.REPORT: str(report),
                binding.HOMES["codex"]: str(home),
                "AGENTIHOOKS_PROFILE": "machine-default",
                "CODEX_THREAD_ID": thread,
            }
            with patch.dict(os.environ, shell), patch.object(os, "getppid", return_value=1):
                try:
                    return binding.validate(canary)["state"] == "validated"
                except ValueError:
                    return False

        return not validates("thread-other") and validates(THREAD)
