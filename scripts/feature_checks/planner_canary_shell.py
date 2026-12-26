"""Live check that a sandboxed Codex planner proves its profile when its shell loaded another profile name from the
machine's env files, and that another thread stays refused, asked of the installed code over a launch record of its
own."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

THREAD, CANARY = "thread-probe", "canary-probe"


def proven() -> bool:
    """Whether the planner's own thread validates under a replaced profile name and a foreign thread does not."""
    from scripts.profiles import binding

    with TemporaryDirectory() as folder:
        home, report = str(Path(folder).resolve()), Path(folder) / "report.json"
        role = {"profile": "planner", "harness": "codex", "home": home}
        ran = dict.fromkeys(("pid", "start", "account", "model", "effort"), 2)
        launch = {**role, **ran, "thread": THREAD, "report": str(report)}
        request = {**role, "state": "pending", "rendered": {**role, "canary": CANARY}, "sandbox_launch": launch}
        report.write_text(json.dumps(request))

        def validates(thread: str) -> bool:
            shell = {
                binding.REPORT: str(report),
                binding.HOMES["codex"]: home,
                "AGENTIHOOKS_PROFILE": "machine-default",
                "CODEX_THREAD_ID": thread,
            }
            with (
                patch.dict(os.environ, shell),
                patch.object(os, "getppid", return_value=1),
                patch.object(binding, "_report", Mock()),
            ):
                try:
                    return binding.validate(CANARY)["state"] == "validated"
                except ValueError:
                    return False

        return validates(THREAD) and not validates("thread-other")
