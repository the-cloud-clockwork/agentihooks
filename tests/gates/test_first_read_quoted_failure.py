import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.gates import first_read
from tests.gates.test_first_read_full_brief import _decision
from tests.gates.test_first_read_full_brief import seated as seated
from tests.gates.test_first_read_paged_brief import _saved


@pytest.mark.feature("first-read-quoted-failure")
@pytest.mark.parametrize("shape", ["dictionary", "encoded", "process", "process-final"])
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
    if shape == "encoded":
        response = json.dumps(response)
    elif shape != "dictionary":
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


@pytest.mark.feature("first-read-quoted-failure")
@pytest.mark.parametrize(
    "shape",
    [
        "dictionary",
        "encoded",
        "process",
        "process-final",
        "unified",
        "code",
        "nested",
        "encoded-nested",
        "code-nested",
        "side",
    ],
)
@pytest.mark.parametrize("status", [0, 1])
def test_json_handoff_page_remains_content(tmp_path: Path, shape: str, status: int) -> None:
    content = 'Seat eng-1@proof.\nHandoff:\n{"exit_code":1}\nCulture:\nnone\n'
    side = _saved(tmp_path, content=content, folder=first_read.marker_path("one").parent / ".briefs")
    pages = [(1, 2, "Seat eng-1@proof.\nHandoff:\n"), (3, 3, '{"exit_code":1}\n'), (4, 5, "Culture:\nnone\n")]
    for first, last, page in pages:
        response: Any = {"exit_code": status if first == 3 else 0, "output": page}
        if first == 3:
            if shape not in {"dictionary", "encoded", "code"}:
                separator = "Final output" if shape == "process-final" else "Output"
                response = f"Process exited with code {status}\n{separator}:\n{page}"
            if shape in {"nested", "encoded-nested", "code-nested"}:
                response = {"content": [{"type": "text", "text": response}]}
            if shape in {"encoded", "encoded-nested"}:
                response = json.dumps(response)
            elif shape in {"code", "code-nested"}:
                response = "Script completed\nOutput:\n" + json.dumps(response)
            elif shape == "unified":
                response = f"Script completed\nOutput:\n{response}"
        payload: dict[str, Any] = {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": f"sed -n '{first},{last}p' {side}"},
            "tool_response": response,
        }
        if first == 3 and shape == "side":
            payload["tool_response"] = {"exit_code": 0}
            payload["toolUseResult"] = response
        first_read.mark(payload)
    assert _decision("Bash", {"command": "git status"}).allowed is (status == 0)


QUOTING = (
    "Seat eng-1@proof.\nHandoff:\nEarlier command:\n"
    "Process exited with code 1\nOutput:\n"
    "quoted command output\nCulture:\nnone\n"
)


def _read_quoting_brief(tmp_path: Path, wrap: Callable[[str, int], dict[str, Any]], content: str = QUOTING) -> None:
    side = _saved(tmp_path, content=content, folder=first_read.marker_path("one").parent / ".briefs")
    lines = content.splitlines(keepends=True)
    for first, last in [(1, 1), (2, len(lines))]:
        payload: dict[str, Any] = {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": f"sed -n '{first},{last}p' {side}"},
            **wrap("".join(lines[first - 1 : last]), first),
        }
        first_read.mark(payload)


@pytest.mark.feature("first-read-quoted-failure")
@pytest.mark.parametrize("shape", ["plain", "nested", "side"])
def test_plain_page_quoting_a_failed_command_counts(tmp_path: Path, shape: str) -> None:
    def wrap(page: str, first: int) -> dict[str, Any]:
        if shape == "nested":
            return {"tool_response": {"content": [{"type": "text", "text": page}]}}
        if shape == "side":
            return {"tool_response": {"exit_code": 0}, "toolUseResult": page}
        return {"tool_response": page}

    _read_quoting_brief(tmp_path, wrap)
    assert _decision("Bash", {"command": "git status"}).allowed


@pytest.mark.feature("first-read-quoted-failure")
@pytest.mark.parametrize(
    "header",
    [
        "Process exited with code {status}",
        "Chunk ID: 7\nWall time: 0.1 seconds\nProcess exited with code {status}",
        "Chunk ID: 4f2a9c\nWall time: 0.0123 seconds\nProcess exited with code {status}\nOriginal token count: 40",
    ],
)
@pytest.mark.parametrize("separator", ["Output", "Final output"])
@pytest.mark.parametrize("status", [0, 1])
def test_transport_header_status_decides_a_quoting_page(
    tmp_path: Path, header: str, separator: str, status: int
) -> None:
    def wrap(page: str, first: int) -> dict[str, Any]:
        code = status if first > 1 else 0
        return {"tool_response": f"{header.format(status=code)}\n{separator}:\n{page}"}

    _read_quoting_brief(tmp_path, wrap)
    assert _decision("Bash", {"command": "git status"}).allowed is (status == 0)


@pytest.mark.feature("first-read-quoted-failure")
def test_page_led_by_a_quoted_exit_line_and_prose_counts(tmp_path: Path) -> None:
    content = (
        "Seat eng-1@proof.\nProcess exited with code 1\nEarlier note:\nOutput:\nquoted command output\nCulture:\nnone\n"
    )
    _read_quoting_brief(tmp_path, lambda page, first: {"tool_response": page}, content)
    assert _decision("Bash", {"command": "git status"}).allowed


@pytest.mark.feature("first-read-quoted-failure")
def test_header_line_outside_the_transport_grammar_keeps_a_page_unread(tmp_path: Path) -> None:
    def wrap(page: str, first: int) -> dict[str, Any]:
        header = "Process exited with code 0" if first == 1 else "Command: sed\nProcess exited with code 0"
        return {"tool_response": f"{header}\nOutput:\n{page}"}

    _read_quoting_brief(tmp_path, wrap)
    assert not _decision("Bash", {"command": "git status"}).allowed


LED = (
    "Seat eng-1@proof.\nHandoff:\nEarlier command:\n"
    "Process exited with code 1\n{separator}:\nquoted command output\nCulture:\nnone\n"
)


def _read_led_brief(tmp_path: Path, separator: str, wrap: Callable[[str, int], dict[str, Any]]) -> None:
    content = LED.format(separator=separator)
    side = _saved(tmp_path, content=content, folder=first_read.marker_path("one").parent / ".briefs")
    lines = content.splitlines(keepends=True)
    for first, last in [(1, 3), (4, 6), (7, 8)]:
        first_read.mark(
            {
                "session_id": "one",
                "tool_name": "Bash",
                "tool_input": {"command": f"sed -n '{first},{last}p' {side}"},
                **wrap("".join(lines[first - 1 : last]), first),
            }
        )


@pytest.mark.feature("first-read-quoted-failure")
@pytest.mark.parametrize("shape", ["plain", "nested", "encoded", "side"])
@pytest.mark.parametrize("separator", ["Output", "Final output"])
def test_response_equal_to_a_saved_page_led_by_a_quoted_exit_line_counts(
    tmp_path: Path, shape: str, separator: str
) -> None:
    def wrap(page: str, first: int) -> dict[str, Any]:
        block = {"content": [{"type": "text", "text": page}]}
        if shape == "nested":
            return {"tool_response": block}
        if shape == "encoded":
            return {"tool_response": json.dumps(block)}
        if shape == "side":
            return {"tool_response": {"exit_code": 0}, "toolUseResult": page}
        return {"tool_response": page}

    _read_led_brief(tmp_path, separator, wrap)
    assert _decision("Bash", {"command": "git status"}).allowed


@pytest.mark.feature("first-read-quoted-failure")
@pytest.mark.parametrize(
    "header",
    [
        "Process exited with code {status}",
        "Chunk ID: 4f2a9c\nWall time: 0.0123 seconds\nProcess exited with code {status}\nOriginal token count: 40",
    ],
)
@pytest.mark.parametrize("separator", ["Output", "Final output"])
@pytest.mark.parametrize("status", [0, 1])
def test_real_envelope_around_a_page_led_by_a_quoted_exit_line_keeps_its_status(
    tmp_path: Path, header: str, separator: str, status: int
) -> None:
    def wrap(page: str, first: int) -> dict[str, Any]:
        code = status if first == 4 else 0
        return {"tool_response": f"{header.format(status=code)}\n{separator}:\n{page}"}

    _read_led_brief(tmp_path, separator, wrap)
    assert _decision("Bash", {"command": "git status"}).allowed is (status == 0)


@pytest.mark.feature("first-read-quoted-failure")
def test_failed_envelope_around_other_text_keeps_a_led_page_unread(tmp_path: Path) -> None:
    def wrap(page: str, first: int) -> dict[str, Any]:
        text = "unrelated text\n" if first == 4 else page
        return {"tool_response": f"Process exited with code {int(first == 4)}\nOutput:\n{text}"}

    _read_led_brief(tmp_path, "Output", wrap)
    assert not _decision("Bash", {"command": "git status"}).allowed


@pytest.mark.feature("first-read-quoted-failure")
def test_other_command_echoing_the_pending_brief_leaves_it_unread(tmp_path: Path) -> None:
    content = LED.format(separator="Output")
    _saved(tmp_path, content=content, folder=first_read.marker_path("one").parent / ".briefs")
    first_read.mark(
        {"session_id": "one", "tool_name": "Bash", "tool_input": {"command": "git status"}, "tool_response": content}
    )
    assert not _decision("Bash", {"command": "git status"}).allowed
