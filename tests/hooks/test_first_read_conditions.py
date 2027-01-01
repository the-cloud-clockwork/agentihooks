import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import seat_brief
from scripts.gates import first_read
from scripts.gates.base import Call, Who

TRUNCATION = "Warning: truncated output (original token count: 51981)\nTotal output lines: 740\n\n"
CODEX_BRIEF = "\n".join(
    ["Seat eng-1@rig-grade-swarm.", "Handoff:", "none", "Learned notes:"]
    + [f"note {number}: " + "y" * 270 for number in range(1, 737)]
)


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "agentihooks"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@1")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))


@pytest.mark.feature("first-read-gate")
@pytest.mark.parametrize(
    "response",
    [
        {"exit_code": 0},
        {"stdout": "brief", "stderr": "", "interrupted": False},
        "Process exited with code 0\nFinal output:\nbrief",
        {"content": [{"type": "text", "text": '{"exit_code": 0, "output": "brief"}'}]},
        "Chunk ID: 7\nWall time: 0.1 seconds\nProcess exited with code 0\nOutput:\nbrief",
    ],
)
def test_successful_brief_marks_its_session(response: Any) -> None:
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": response,
        }
    )
    assert first_read.marker_path("one").read_text() == "1"
    assert not first_read.marker_path("two").exists()


@pytest.mark.feature("first-read-gate")
@pytest.mark.parametrize(
    "response",
    [
        {"exit_code": 1},
        {"exit_code": 0, "session_id": 123},
        {"interrupted": True},
        {"isError": True},
        "Process exited with code 1\n",
        {"output": "brief"},
        {"isError": True, "exit_code": 0},
        {"is_error": True, "exit_code": 0},
        {"interrupted": True, "exit_code": 0},
        {"stdout": "brief", "stderr": ""},
        "Chunk ID: 7\nFinal output:\nProcess exited with code 0\nFinal output:\ndone",
        'Chunk ID: 7\nOutput:\n{"exit_code": 0}',
        'Script completed\nOutput:\nfailed\nOutput:\n{"exit_code": 0}',
    ],
)
def test_unsuccessful_or_running_brief_does_not_mark(response: Any) -> None:
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": response,
        }
    )
    assert not first_read.marker_path("one").exists()


@pytest.mark.feature("first-read-gate")
def test_unrelated_command_and_standalone_do_not_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    payload: dict[str, Any] = {
        "session_id": "one",
        "tool_name": "Bash",
        "tool_input": {"command": "pwd"},
        "tool_response": {"exit_code": 0},
    }
    first_read.mark(payload)
    assert not first_read.marker_path("one").exists()
    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME")
    payload["tool_input"] = {"command": "agentihooks seat brief"}
    first_read.mark(payload)
    assert not first_read.marker_path("one").exists()


@pytest.mark.feature("first-read-gate")
def test_compaction_clears_only_current_session() -> None:
    for session in ("one", "two"):
        path = first_read.marker_path(session)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("1")
    first_read.reset({"session_id": "one", "source": "startup"})
    assert first_read.marker_path("one").exists()
    first_read.reset({"session_id": "one", "source": "compact"})
    assert not first_read.marker_path("one").exists()
    assert first_read.marker_path("two").read_text() == "1"


@pytest.mark.feature("first-read-gate")
@pytest.mark.parametrize(
    "response",
    [
        'Script completed\nWall time: 1 seconds\nOutput:\n{"exit_code": 0, "output": "brief"}',
        {"type": "text", "text": '{"exit_code": 0}'},
    ],
)
def test_codex_code_mode_success_marks(response: Any) -> None:
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": 'const r = await tools.exec_command({cmd: "agentihooks seat brief"}); text(r);'},
            "tool_response": response,
        }
    )
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-gate")
@pytest.mark.parametrize(
    "response",
    [
        "Seat ci-1@rig-grade-swarm.\nHandoff:\n# Handoff v2\n",
        "Seat eng-1@rig-grade-swarm.\nHandoff:\nnone\nCulture:\nnone\n",
        f"{seat_brief.NO_SEAT}\n",
    ],
)
def test_codex_plain_brief_output_marks(response: str) -> None:
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": response,
        }
    )
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-gate")
@pytest.mark.parametrize(
    "response",
    [
        "seat brief: Error 111 connecting to localhost:6379. Connection refused.\n",
        "Warning: truncated output (original token count: 12)\nTotal output lines: 2\n\nseat brief: store failed\n",
        "On branch dev\nnothing to commit\n",
        "notes\nSeat eng-1@rig-grade-swarm.\n",
        "Seat eng-1@rig-grade-swarm\n",
        "Seat .\n",
        "Warning: truncated output (original token count: )\nTotal output lines: 1\n\nSeat eng-1@rig-grade-swarm.\n",
        "Warning: truncated output (original token count: 9)\nTotal output lines: \n\nSeat eng-1@rig-grade-swarm.\n",
        "Warning: truncated output (original token count: 9)\nTotal output lines: 1\n\n\nSeat eng-1@rig-grade-swarm.\n",
        "",
    ],
)
def test_codex_plain_output_without_brief_header_does_not_mark(response: str) -> None:
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": response,
        }
    )
    assert not first_read.marker_path("one").exists()


def _codex_brief(monkeypatch: pytest.MonkeyPatch, code: int = 0, text: str = CODEX_BRIEF) -> Path:
    def render(argv: list[str], environ: Any = None) -> int:
        assert argv == ["brief"]
        print("seat brief: notes pruned", file=sys.stderr)
        print(text)
        return code

    monkeypatch.setattr(seat_brief, "main", render)
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": TRUNCATION + CODEX_BRIEF[:9000] + "\n…180000 tokens truncated…\n" + CODEX_BRIEF[-900:],
        }
    )
    return first_read.marker_path("one").parent / ".briefs" / "one"


def _decide(tool: str, args: dict[str, Any], session: str = "one") -> Any:
    return first_read.FirstRead().decide(
        Call(tool=tool, tool_input=args, session=session), Who(name="engineer@1", swarm="proof"), None
    )


def _shell(command: str, response: Any) -> None:
    first_read.mark(
        {"session_id": "one", "tool_name": "Bash", "tool_input": {"command": command}, "tool_response": response}
    )


@pytest.mark.feature("first-read-codex-saved-brief")
def test_truncated_codex_brief_saves_the_whole_brief_and_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = _codex_brief(monkeypatch)
    assert not first_read.marker_path("one").exists()
    assert saved.read_text().splitlines() == CODEX_BRIEF.splitlines()
    assert len(CODEX_BRIEF.splitlines()) == 740
    refusal = _decide("Bash", {"command": "git status"})
    assert not refusal.allowed
    assert refusal.reason == (
        f"Read the full saved seat brief at {saved} before using other tools. "
        f"Print it with sed -n 'FIRST,LASTp' {saved} in pages of at most 106 lines, which fit the Codex output cap; "
        "pages count once they cover every line, and a page cut by the Codex output cap does not."
    )


@pytest.mark.feature("first-read-codex-saved-brief")
def test_paging_at_the_named_length_fits_the_output_cap_and_unlocks(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = _codex_brief(monkeypatch)
    lines = CODEX_BRIEF.splitlines()
    size = first_read.page_lines(saved.read_text())
    assert size == 106
    assert f"pages of at most {size} lines" in _decide("Write", {}).reason
    budget = first_read.CODEX_TOOL_OUTPUT_TOKENS * first_read.CODEX_BYTES_PER_TOKEN
    for first in range(1, len(lines) + 1, size):
        assert not first_read.marker_path("one").exists()
        command = f"sed -n '{first},{first + size - 1}p' {saved}"
        body = "\n".join(lines[first - 1 : first - 1 + size]) + "\n"
        assert len(body.encode()) <= budget * 3 // 4
        assert _decide("Bash", {"command": command}).allowed
        _shell(command, body)
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-codex-saved-brief")
@pytest.mark.parametrize(
    ("config", "size", "words"),
    [
        ("tool_output_token_limit = 2000\n", 21, "21 lines,"),
        ("tool_output_token_limit = 1\n", 1, "1 line,"),
        ("tool_output_token_limit = 0\n", 106, "106 lines,"),
        ("model = 'o3'\n", 106, "106 lines,"),
        ("[", 106, "106 lines,"),
    ],
)
def test_page_length_follows_the_codex_tool_output_token_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config: str, size: int, words: str
) -> None:
    (tmp_path / "codex").mkdir()
    (tmp_path / "codex" / "config.toml").write_text(config)
    saved = _codex_brief(monkeypatch)
    assert first_read.page_lines(saved.read_text()) == size
    assert f"pages of at most {words} which fit" in _decide("Write", {}).reason


@pytest.mark.feature("first-read-codex-saved-brief")
def test_page_length_counts_the_newline_of_the_longest_line() -> None:
    assert first_read.page_lines("Seat eng-1@proof.\n" + ("z" * 149 + "\n") * 201) == 200


@pytest.mark.feature("first-read-codex-saved-brief")
def test_a_variable_line_brief_that_fits_the_budget_takes_one_saved_read(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = [
        "Seat eng-1@proof.",
        "Handoff:",
        "h" * 1800,
        *["h" * 240 for _ in range(29)],
        "Culture:",
        "c" * 1800,
        *["c" * 240 for _ in range(26)],
        "Latest recap:",
        "none",
        "Canon notes:",
        "λ" * 900,
        *["n" * 240 for _ in range(30)],
        "Learned notes:",
        "none",
    ]
    text = "\n".join(lines) + "\n"
    monkeypatch.setattr(first_read, "_codex_output_tokens", lambda: 10000)
    saved = _codex_brief(monkeypatch, text=text)
    budget = 10000 * first_read.CODEX_BYTES_PER_TOKEN * 3 // 4
    assert len(text.encode()) <= budget
    size = first_read.page_lines(saved.read_text())
    assert size == len(lines)
    assert not first_read.marker_path("one").exists()
    command = f"sed -n '1,{size}p' {saved}"
    assert _decide("Bash", {"command": command}).allowed
    _shell(command, text)
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-codex-saved-brief")
@pytest.mark.parametrize("lengths", [(1000, 10, 10, 1000, 10), (10, 1000, 1000, 10, 10), (149, 149, 149)])
def test_variable_page_lengths_fit_at_every_start(monkeypatch: pytest.MonkeyPatch, lengths: tuple[int, ...]) -> None:
    monkeypatch.setattr(first_read, "_codex_output_tokens", lambda: 1000)
    lines = ["λ" * length for length in lengths] * 20
    content = "\n".join(lines) + "\n"
    size = first_read.page_lines(content)
    budget = 1000 * first_read.CODEX_BYTES_PER_TOKEN * 3 // 4
    for start in range(len(lines)):
        assert len(("\n".join(lines[start : start + size]) + "\n").encode()) <= budget
    assert any(
        len(("\n".join(lines[start : start + size + 1]) + "\n").encode()) > budget
        for start in range(len(lines) - size)
    )


@pytest.mark.feature("first-read-codex-saved-brief")
@pytest.mark.parametrize("shape", ["plain", "stdout", "process", "unified", "code", "cat"])
def test_shell_pages_of_the_saved_codex_brief_unlock(monkeypatch: pytest.MonkeyPatch, shape: str) -> None:
    saved = _codex_brief(monkeypatch)
    lines = CODEX_BRIEF.splitlines()
    pages = [(1, 740)] if shape == "cat" else [(1, 400), (401, 800)]
    for number, (first, last) in enumerate(pages, 1):
        command = f"cat {saved}" if shape == "cat" else f"sed -n '{first},{last}p' {saved}"
        if shape == "code":
            command = "tools.exec_command({cmd: " + json.dumps(command) + "})"
        assert _decide("Bash", {"command": command}).allowed
        body = "\n".join(lines[first - 1 : last]) + "\n"
        result = {
            "chunk_id": "b14e46",
            "wall_time_seconds": 0.000034667,
            "exit_code": 0,
            "original_token_count": 1130,
            "output": body,
        }
        response = {
            "plain": body,
            "cat": body,
            "stdout": {"stdout": body, "stderr": "", "interrupted": False},
            "process": f"Process exited with code 0\nOutput:\n{body}",
            "unified": f"Chunk ID: 7\nWall time: 0.1 seconds\nProcess exited with code 0\nOutput:\n{body}",
            "code": "Script completed\nWall time 3.0 seconds\nOutput:\n" + json.dumps(result),
        }[shape]
        _shell(command, response)
        assert first_read.marker_path("one").exists() is (number == len(pages))


@pytest.mark.feature("first-read-codex-saved-brief")
def test_a_truncated_or_wrong_shell_page_does_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = _codex_brief(monkeypatch)
    lines = CODEX_BRIEF.splitlines()
    first_page = f"sed -n '1,400p' {saved}"
    _shell(first_page, TRUNCATION + "\n".join(lines[:400]))
    _shell(f"sed -n '401,740p' {saved}", "\n".join(lines[401:740]))
    _shell(f"sed -n '401,740p' {saved}", "\n".join(lines[400:739]))
    assert not first_read.marker_path("one").exists()
    _shell(first_page, "\n".join(lines[:400]))
    assert not first_read.marker_path("one").exists()
    _shell(f"sed -n '401,740p' {saved}", "\n".join(lines[400:740]))
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-codex-saved-brief")
@pytest.mark.parametrize(
    "command",
    [
        "sed -n '1,5p' {saved} | head",
        "cat {saved}; rm -rf /tmp/x",
        "sed -n '1,5p' briefs/one",
        "sed -i '1d' {saved}",
        "sed -n '1,5p' {saved} {saved}",
        "sed -n '0,5p' {saved}",
        "head -n 5 {saved}",
        "cat {saved}.bak",
        "cat $HOME/.agentihooks/first-read/.briefs/one",
        "cat /dev/null {saved}",
        "text(await tools.exec_command({{cmd: \"sed -n '1,5p' {saved}\"}})); fetch(1);",
    ],
)
def test_shell_reads_stay_limited_to_the_gate_saved_brief(monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    saved = _codex_brief(monkeypatch)
    assert not _decide("Bash", {"command": command.format(saved=saved)}).allowed
    assert not _decide("Bash", {"command": f"cat {saved}"}, "two").allowed


@pytest.mark.feature("first-read-codex-saved-brief")
@pytest.mark.parametrize(
    ("code", "text"), [(1, "seat brief: store failed"), (0, "seat brief: store failed"), (1, CODEX_BRIEF)]
)
def test_a_failed_brief_render_keeps_the_generic_refusal(monkeypatch: pytest.MonkeyPatch, code: int, text: str) -> None:
    saved = _codex_brief(monkeypatch, code, text)
    assert not saved.exists()
    assert _decide("Write", {}).reason == first_read.REASON


@pytest.mark.feature("first-read-codex-saved-brief")
def test_a_rerun_truncated_codex_brief_saves_it_again(monkeypatch: pytest.MonkeyPatch) -> None:
    again = CODEX_BRIEF.replace("note ", "entry ")
    saved = _codex_brief(monkeypatch)
    _codex_brief(monkeypatch, text=again)
    assert saved.read_text().splitlines() == again.splitlines()
    assert str(saved) in _decide("Write", {}).reason


@pytest.mark.feature("first-read-codex-saved-brief")
def test_read_and_shell_pages_of_one_saved_brief_add_up(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = _codex_brief(monkeypatch)
    lines = CODEX_BRIEF.splitlines()
    page = {"filePath": str(saved), "content": "\n".join(lines[:400]), "numLines": 400, "startLine": 1}
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Read",
            "tool_input": {"file_path": str(saved), "offset": 1, "limit": 400},
            "tool_response": {"type": "text", "file": {**page, "totalLines": len(lines)}},
        }
    )
    assert not first_read.marker_path("one").exists()
    _shell(f"sed -n '401,740p' {saved}", "\n".join(lines[400:]) + "\n")
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-codex-saved-brief")
def test_a_removed_saved_codex_brief_names_no_page_length_and_takes_no_page(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = _codex_brief(monkeypatch)
    saved.unlink()
    assert _decide("Write", {}).reason == (
        f"Read the full saved seat brief at {saved} before using other tools. "
        f"Print it with sed -n 'FIRST,LASTp' {saved}; pages count once they cover every line, "
        "and a page cut by the Codex output cap does not."
    )
    _shell(f"sed -n '1,740p' {saved}", CODEX_BRIEF + "\n")
    assert not first_read.marker_path("one").exists()


@pytest.mark.feature("first-read-codex-saved-brief")
def test_a_shell_page_that_failed_does_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = _codex_brief(monkeypatch)
    command = f"sed -n '1,740p' {saved}"
    _shell(command, {"exit_code": 1, "output": CODEX_BRIEF + "\n"})
    assert not first_read.marker_path("one").exists()
    _shell(command, {"exit_code": 0, "output": CODEX_BRIEF + "\n"})
    assert first_read.marker_path("one").read_text() == "1"


def _command_brief(monkeypatch: pytest.MonkeyPatch, environ: dict[str, str], text: str = CODEX_BRIEF) -> Path:
    def read(args: Any, environ: Any) -> str:
        return text

    monkeypatch.setattr(seat_brief, "seat_text", read)
    assert seat_brief.main(["brief"], environ) == 0
    return first_read.marker_path("one").parent / ".briefs" / "one"


def _hook_without_store(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable(argv: list[str], environ: Any = None) -> int:
        raise AssertionError("the hook read the store")

    with monkeypatch.context() as patched:
        patched.setattr(seat_brief, "main", unreachable)
        _shell("agentihooks seat brief", TRUNCATION + CODEX_BRIEF[:9000] + "\n…180000 tokens truncated…\n")


@pytest.mark.feature("first-read-codex-saved-brief")
def test_a_truncated_codex_brief_uses_the_copy_its_command_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = _command_brief(monkeypatch, {"CODEX_SESSION_ID": "one"})
    _hook_without_store(monkeypatch)
    assert not first_read.marker_path("one").exists()
    refusal = _decide("Bash", {"command": "git status"})
    assert not refusal.allowed
    assert refusal.reason.startswith(f"Read the full saved seat brief at {saved} before using other tools. ")
    lines = CODEX_BRIEF.splitlines()
    for first, last in ((1, 400), (401, 740)):
        assert not first_read.marker_path("one").exists()
        _shell(f"sed -n '{first},{last}p' {saved}", "\n".join(lines[first - 1 : last]) + "\n")
    assert first_read.marker_path("one").read_text() == "1"
    assert not saved.exists()


@pytest.mark.feature("first-read-codex-saved-brief")
def test_a_repeated_brief_command_replaces_the_copy_the_hook_uses(monkeypatch: pytest.MonkeyPatch) -> None:
    again = CODEX_BRIEF.replace("note ", "entry ")
    _command_brief(monkeypatch, {"CODEX_SESSION_ID": "one"})
    _hook_without_store(monkeypatch)
    os.utime(first_read.marker_path("one").parent / ".pending" / "one", (1, 1))
    saved = _command_brief(monkeypatch, {"CODEX_SESSION_ID": "one"}, again)
    _hook_without_store(monkeypatch)
    assert saved.read_text() == again + "\n"
    assert str(saved) in _decide("Write", {}).reason


@pytest.mark.feature("first-read-codex-saved-brief")
@pytest.mark.parametrize(
    "environ",
    [
        {"CODEX_SESSION_ID": "one"},
        {"CLAUDE_CODE_SESSION_ID": "one"},
        {"CODEX_SESSION_ID": "one", "CLAUDE_CODE_SESSION_ID": "launcher"},
    ],
)
def test_the_brief_command_saves_what_it_printed_for_its_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], environ: dict[str, str]
) -> None:
    saved = _command_brief(monkeypatch, environ)
    assert saved.read_text() == capsys.readouterr().out == CODEX_BRIEF + "\n"
    assert saved.stat().st_mode & 0o777 == 0o600
    assert [path.name for path in saved.parent.iterdir()] == ["one"]


@pytest.mark.feature("first-read-codex-saved-brief")
@pytest.mark.parametrize("environ", [{}, {"CODEX_SESSION_ID": ""}, {"CODEX_SESSION_ID": "../one"}])
def test_the_brief_command_saves_nothing_without_a_valid_session(
    monkeypatch: pytest.MonkeyPatch, environ: dict[str, str]
) -> None:
    assert not _command_brief(monkeypatch, environ).parent.exists()


@pytest.mark.feature("first-read-codex-saved-brief")
def test_the_brief_command_still_prints_when_its_copy_cannot_be_saved(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = first_read.marker_path("one").parent
    folder.mkdir(parents=True)
    (folder / ".briefs").write_text("")
    _command_brief(monkeypatch, {"CODEX_SESSION_ID": "one"})
    assert capsys.readouterr().out == CODEX_BRIEF + "\n"


@pytest.mark.feature("first-read-codex-saved-brief")
def test_the_brief_command_saves_the_outage_notice_it_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm.store import Unreachable

    def down(args: Any, environ: Any) -> str:
        raise Unreachable("store down")

    def words(environ: Any) -> str:
        return "typed words\n"

    monkeypatch.setattr(seat_brief, "seat_text", down)
    monkeypatch.setattr(seat_brief, "offline_words", words)
    assert seat_brief.main(["brief"], {"CODEX_SESSION_ID": "one"}) == 1
    saved = first_read.marker_path("one").parent / ".briefs" / "one"
    assert saved.read_text() == capsys.readouterr().out == f"{seat_brief.UNREACHABLE}\ntyped words\n"


def _enveloped(shape: str, code: int, body: str) -> str:
    if shape == "code":
        return "Script completed\nWall time 3.0 seconds\nOutput:\n" + json.dumps({"exit_code": code, "output": body})
    head = "Chunk ID: 7\nWall time: 0.1 seconds\n" if shape == "unified" else ""
    return f"{head}Process exited with code {code}\nOutput:\n{body}"


@pytest.mark.feature("first-read-codex-saved-brief")
@pytest.mark.parametrize("shape", ["process", "unified", "code"])
def test_enveloped_shell_pages_keep_blank_lines_at_their_edges(monkeypatch: pytest.MonkeyPatch, shape: str) -> None:
    lines = CODEX_BRIEF.splitlines()
    lines[399] = lines[400] = ""
    saved = _codex_brief(monkeypatch, text="\n".join(lines))
    for first, last in ((1, 400), (401, 740)):
        assert not first_read.marker_path("one").exists()
        body = "\n".join(lines[first - 1 : last]) + "\n"
        _shell(f"sed -n '{first},{last}p' {saved}", _enveloped(shape, 0, body))
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-codex-saved-brief")
@pytest.mark.parametrize("shape", ["process", "unified", "code"])
def test_an_enveloped_shell_page_with_a_failed_status_does_not_count(
    monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    saved = _codex_brief(monkeypatch)
    command = f"sed -n '1,740p' {saved}"
    _shell(command, _enveloped(shape, 1, CODEX_BRIEF + "\n"))
    assert not first_read.marker_path("one").exists()
    _shell(command, _enveloped(shape, 0, CODEX_BRIEF + "\n"))
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-codex-saved-brief")
def test_a_symlinked_home_unlocks_the_saved_codex_brief(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    real = tmp_path / "real-home"
    real.mkdir()
    link = tmp_path / "linked-home"
    link.symlink_to(real)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(link))
    saved = _codex_brief(monkeypatch).resolve()
    assert saved.is_relative_to(real)
    assert str(saved) in _decide("Write", {}).reason
    command = f"sed -n '1,740p' {saved}"
    assert _decide("Bash", {"command": command}).allowed
    _shell(command, CODEX_BRIEF)
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-gate")
@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "Read", "tool_input": {"command": "agentihooks seat brief"}, "tool_response": {"exit_code": 0}},
        {"tool_name": "Bash", "tool_input": {"command": "agentihooks seat brief"}, "tool_response": {"exit_code": 0}},
        {"tool_name": "Write", "tool_input": {"command": "agentihooks seat brief"}, "tool_response": {"exit_code": 0}},
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": None,
        },
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": {"is_error": True},
        },
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": {"content": [{"type": "text", "text": '{"exit_code": 1}'}]},
        },
    ],
)
def test_missing_or_unsuccessful_call_never_marks(payload: dict[str, Any]) -> None:
    first_read.mark(payload)
    assert not first_read.marker_path("one").exists()
    first_read.reset({"source": "compact"})
    assert not first_read.marker_path("one").exists()


@pytest.mark.feature("first-read-gate")
def test_failed_status_cannot_be_overridden_by_stdout() -> None:
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": "Process exited with code 1\nFinal output:\nProcess exited with code 0",
        }
    )
    assert not first_read.marker_path("one").exists()


@pytest.mark.feature("first-read-gate")
def test_standalone_start_clears_old_membership(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.gates.base import Who

    def standalone() -> Who:
        return Who()

    path = first_read.membership_path("one")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("1")
    monkeypatch.setattr(first_read.Who, "from_env", standalone)
    first_read.reset({"session_id": "one", "source": "startup"})
    assert not path.exists()


@pytest.mark.feature("first-read-gate")
def test_reset_without_existing_files_leaves_only_membership(monkeypatch: pytest.MonkeyPatch) -> None:
    first_read.reset({"source": "startup"})
    first_read.reset({"session_id": "fresh", "source": "compact"})
    folder = first_read.marker_path("fresh").parent
    assert sorted(path.name for path in folder.rglob("*")) == [".members", "fresh"]
    assert first_read.membership_path("fresh").read_text() == "1"
    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME")
    first_read.reset({"session_id": "other", "source": "startup"})
    assert not first_read.membership_path("other").exists()
