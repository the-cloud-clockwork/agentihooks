from pathlib import Path
from typing import Any

import pytest

from scripts.gates import first_read
from tests.gates.test_first_read_full_brief import _decision
from tests.gates.test_first_read_full_brief import seated as seated
from tests.gates.test_first_read_paged_brief import _saved


@pytest.mark.feature("first-read-quoted-failure")
@pytest.mark.parametrize("shape", ["dictionary", "process", "process-final"])
@pytest.mark.parametrize("first", [1, 3])
@pytest.mark.parametrize("status", [0, 1])
def test_saved_page_uses_transport_status(tmp_path: Path, shape: str, first: int, status: int) -> None:
    quoted_status = 1 if status == 0 else 0
    content = (
        "Seat eng-1@proof.\nHandoff:\nEarlier command:\n"
        f"Process exited with code {quoted_status}\nOutput:\n"
        "quoted command output\nCulture:\nnone\n"
    )
    side = _saved(tmp_path, content=content, folder=first_read.marker_path("one").parent / ".briefs")
    lines = content.splitlines(keepends=True)
    if first > 1:
        first_read.mark(
            {
                "session_id": "one",
                "tool_name": "Bash",
                "tool_input": {"command": f"sed -n '1,{first - 1}p' {side}"},
                "tool_response": {"exit_code": 0, "output": "".join(lines[: first - 1])},
            }
        )
    command = f"sed -n '{first},{len(lines)}p' {side}"
    assert _decision("Bash", {"command": command}).allowed
    page = "".join(lines[first - 1 :])
    response: Any = {"exit_code": status, "output": page}
    if shape != "dictionary":
        separator = "Final output" if shape == "process-final" else "Output"
        response = f"Process exited with code {status}\n{separator}:\n{page}"
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "tool_response": response,
        }
    )
    assert _decision("Bash", {"command": "git status"}).allowed is (status == 0)
