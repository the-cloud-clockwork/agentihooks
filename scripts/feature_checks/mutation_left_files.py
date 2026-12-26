"""Live check that the mutation run after one that left a file starts at the base of that run, and after one that graded
every file at its head."""

import json
from pathlib import Path
from unittest.mock import patch

from scripts import ci_gate_dispatch

OLD, LAST, PROMOTED, HEAD = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
RUN = {"id": 1, "status": "completed", "conclusion": "failure", "display_title": f"Mutation of {LAST} since {OLD}"}


def _base(left: list[dict[str, str]]) -> str:
    """Return the base the next run starts from after a red run whose report names the files left."""
    started: list[str] = []

    def answer(*command: str) -> str:
        if command[:3] == ("gh", "run", "download"):
            report = {"files": [], "not_mutated": left}
            (Path(command[command.index("--dir") + 1]) / "report.json").write_text(json.dumps(report))
        else:
            started.extend(part.removeprefix("base=") for part in command if part.startswith("base="))
        return ""

    with (
        patch.object(ci_gate_dispatch, "_api", return_value={"workflow_runs": [RUN]}),
        patch.object(ci_gate_dispatch, "_run", answer),
        patch.object(ci_gate_dispatch, "contains", return_value=True),
    ):
        ci_gate_dispatch.start_mutation("o/r", PROMOTED, HEAD)
    return "".join(started)


def taken_again() -> bool:
    return _base([{"path": "scripts/a.py", "reason": "left for the next gate"}]) == OLD and _base([]) == LAST
