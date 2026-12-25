"""Live check that a green CI lab grade counts at the release gate only for a check GitHub skipped, asked of the installed
reader over made up results held in memory."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

APP = "probe"
RAN = {"lint": "skipped", "type-gate": "failure", "test-count": "success"}


def _read(conclusion: str) -> dict[str, str]:
    """The grade the reader hands the gate for each check when the lab ended every one with the conclusion."""
    from scripts import ci_lab_verdict

    held = {"authoritative": json.dumps(dict.fromkeys(RAN, True))}
    needs: dict[str, Any] = {name: {"result": result} for name, result in RAN.items()}
    needs["lab-verdict"] = {"result": "success", "outputs": held}
    posted: dict[str, Any] = {"id": 1, "app": {"slug": APP}, "status": "completed", "conclusion": conclusion}
    with patch.object(ci_lab_verdict, "lab_checks", return_value={name: name for name in RAN}):
        read = ci_lab_verdict.current(Path(), needs, lambda check: [posted], APP)
    outputs: dict[str, str] = read["lab-verdict"]["outputs"]
    return {name: outputs[f"lab_{name}"] for name in RAN}


def kept() -> bool:
    """Whether a check that ran red keeps its own result, while a skipped one takes the lab's grade and a red grade
    still counts beside a green check."""
    return _read("success") == {"lint": "success", "type-gate": "", "test-count": "success"} and _read("failure") == {
        "lint": "failure",
        "type-gate": "",
        "test-count": "failure",
    }
