import json
from pathlib import Path
from typing import Any

import pytest

from scripts.gates import first_read
from scripts.gates.base import Call, Who


@pytest.fixture(autouse=True)
def seated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "agentihooks"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@123-456")
    monkeypatch.delenv("AGENTIHOOKS_QUICK_SEAT", raising=False)


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize("shape", ["metadata", "wrapper", "nested", "truncated", "nested-truncated"])
def test_incomplete_brief_keeps_session_unread(tmp_path: Path, shape: str) -> None:
    side = tmp_path / "tool-results" / "brief.txt"
    side.parent.mkdir()
    side.write_text("Seat eng-1@proof.\nHandoff:\nnone\nCulture:\nnone\n")
    warning = "Warning: truncated output (original token count: 51981)\nTotal output lines: 740\n\n"
    wrapper = (
        f"<persisted-output>\nOutput too large. Full output saved to: {side}\n\nPreview (first 2KB):\nSeat eng-1@proof."
    )
    responses: dict[str, Any] = {
        "metadata": {"exit_code": 0, "persistedOutputPath": str(side), "stdout": "Seat eng-1@proof."},
        "wrapper": {"stdout": wrapper, "interrupted": False},
        "nested": {
            "content": [{"type": "text", "text": '{"exit_code": 0, "persistedOutputPath": ' + f'"{side}"' + "}"}]
        },
        "truncated": warning + side.read_text(),
        "nested-truncated": {"exit_code": 0, "output": warning + side.read_text()},
    }
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": responses[shape],
        }
    )
    assert not first_read.marker_path("one").exists()
    assert first_read.FirstRead().matches(Call(tool="Write", session="one"))


def _saved_brief(
    tmp_path: Path,
    session: str = "one",
    shape: str = "metadata",
    content: str = "Seat eng-1@proof.\nHandoff:\nnone\nCulture:\nnone\n",
) -> Path:
    side = tmp_path / "tool-results" / f"{session}.txt"
    side.parent.mkdir(exist_ok=True)
    side.write_text(content)
    result = {"exit_code": 0, "persistedOutputPath": str(side)}
    payload: dict[str, Any] = {
        "session_id": session,
        "tool_name": "Bash",
        "tool_input": {"command": "agentihooks seat brief"},
        "tool_response": result,
    }
    if shape == "wrapper":
        payload["tool_response"] = {
            "stdout": f"<persisted-output>\nOutput too large. Full output saved to: {side}\n\nPreview (first 2KB):\nSeat eng-1@proof.",
            "interrupted": False,
        }
    elif shape == "nested":
        payload["tool_response"] = {"content": [{"type": "text", "text": json.dumps(result)}]}
    elif shape == "code":
        payload["tool_response"] = "Script completed\nOutput:\n" + json.dumps(result)
    elif shape == "shell":
        payload["tool_response"] = "Process exited with code 0\nFinal output:\n" + json.dumps(result)
    elif shape == "nested-result":
        payload["tool_response"] = {"exit_code": 0, "toolUseResult": result}
    elif shape == "relative":
        payload["tool_response"] = {**result, "persistedOutputPath": str(side.relative_to(tmp_path))}
    elif shape == "root":
        payload["tool_response"] = {"exit_code": 0}
        payload["toolUseResult"] = result
    first_read.mark(payload)
    return side


def _decision(tool: str, args: dict[str, Any], session: str = "one") -> Any:
    return first_read.FirstRead().decide(
        Call(tool=tool, tool_input=args, session=session),
        Who(name="engineer@123-456", swarm="proof"),
        None,
    )


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize(
    "shape", ["metadata", "wrapper", "nested", "code", "shell", "root", "nested-result", "relative"]
)
@pytest.mark.parametrize("key", ["file_path", "path"])
def test_only_pending_brief_read_is_authorized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str, key: str
) -> None:
    monkeypatch.chdir(tmp_path)
    side = _saved_brief(tmp_path, shape=shape)
    assert not first_read.marker_path("one").exists()
    assert _decision("Read", {key: str(side)}).allowed
    assert not _decision("Read", {key: str(side)}, "two").allowed
    assert not _decision("Read", {key: str(side.with_name("foreign.txt"))}).allowed
    assert not _decision("Bash", {"command": f"cat {side}"}).allowed
    refusal = _decision("Write", {})
    assert not refusal.allowed
    assert refusal.reason == (
        f"Read the full saved seat brief at {side} before using other tools. "
        "Read pages with offset and limit count once they cover every line."
    )
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Read",
            "tool_input": {key: str(side)},
            "tool_response": {"file": {"content": side.read_text(), "startLine": 1, "numLines": 5, "totalLines": 5}},
        }
    )
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize("shape", ["structured", "numbered"])
def test_complete_saved_brief_read_unlocks_only_its_session(tmp_path: Path, shape: str) -> None:
    side = _saved_brief(tmp_path)
    content = side.read_text()
    response: Any = {
        "file": {
            "filePath": str(side),
            "content": content,
            "startLine": 1,
            "numLines": 5,
            "totalLines": 5,
        }
    }
    if shape == "numbered":
        response = "\n".join(f"{number}→{line}" for number, line in enumerate(content.splitlines(), 1))
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Read",
            "tool_input": {"file_path": str(side)},
            "tool_response": response,
        }
    )
    assert first_read.marker_path("one").read_text() == "1"
    assert not first_read.marker_path("two").exists()
    assert not _decision("Write", {}, "two").allowed
    assert _decision("Write", {}).allowed


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize("delivery", ["exact-limit", "default-limit", "exit-wrapper"])
def test_complete_read_with_covering_limit_or_exit_wrapper_marks(tmp_path: Path, delivery: str) -> None:
    side = _saved_brief(tmp_path)
    numbered = "\n".join(f"{number}→{line}" for number, line in enumerate(side.read_text().splitlines(), 1))
    args: dict[str, Any] = {"file_path": str(side)}
    response: Any = {"exit_code": 0, "output": numbered}
    if delivery != "exit-wrapper":
        args["limit"] = 5 if delivery == "exact-limit" else 2000
        response = numbered
    first_read.mark({"session_id": "one", "tool_name": "Read", "tool_input": args, "tool_response": response})
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize(
    "fault",
    [
        "partial",
        "offset",
        "limit",
        "foreign-session",
        "foreign-request",
        "foreign-result",
        "boolean-start",
        "boolean-count",
        "wrong-total",
        "boolean-offset",
    ],
)
def test_partial_or_unrelated_read_keeps_session_unread(tmp_path: Path, fault: str) -> None:
    side = _saved_brief(tmp_path)
    file: dict[str, Any] = {
        "filePath": str(side),
        "content": side.read_text(),
        "startLine": 1,
        "numLines": 5,
        "totalLines": 5,
    }
    args: dict[str, Any] = {"file_path": str(side)}
    session = "one"
    if fault == "partial":
        file.update(content="Seat eng-1@proof.\nHandoff:\n", numLines=2)
    elif fault in {"offset", "limit"}:
        args[fault] = 2
    elif fault == "foreign-session":
        session = "two"
    elif fault == "boolean-offset":
        args["offset"] = True
    elif fault == "foreign-request":
        args["file_path"] = str(side.with_name("other.txt"))
    elif fault == "foreign-result":
        file["filePath"] = str(side.with_name("other.txt"))
    elif fault == "boolean-start":
        file["startLine"] = True
    elif fault == "boolean-count":
        file["numLines"] = True
    elif fault == "wrong-total":
        file["totalLines"] = 6
    first_read.mark({"session_id": session, "tool_name": "Read", "tool_input": args, "tool_response": {"file": file}})
    assert not first_read.marker_path("one").exists()
    assert not first_read.marker_path("two").exists()
    assert first_read.FirstRead().matches(Call(tool="Write", session="one"))


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize(
    "fault",
    [
        "failed",
        "is-error",
        "running",
        "exit-code",
        "boolean-exit",
        "interrupted",
        "persisted",
        "truncated",
        "gap",
        "wrong-content",
        "plain",
        "wrapped-plain",
        "text-file",
    ],
)
def test_failed_or_incomplete_read_output_keeps_session_unread(tmp_path: Path, fault: str) -> None:
    side = _saved_brief(tmp_path)
    content = side.read_text()
    response: Any = {"file": {"content": content, "startLine": 1, "numLines": 5, "totalLines": 5}}
    if fault in {"failed", "is-error", "running", "exit-code", "boolean-exit", "interrupted", "persisted"}:
        response.update(
            {
                "failed": {"isError": True},
                "is-error": {"is_error": True},
                "running": {"session_id": 123},
                "exit-code": {"exit_code": 1},
                "boolean-exit": {"exit_code": False},
                "interrupted": {"interrupted": True},
                "persisted": {"persistedOutputPath": str(side)},
            }[fault]
        )
    else:
        numbered = [f"{number}→{line}" for number, line in enumerate(content.splitlines(), 1)]
        if fault == "gap":
            del numbered[2]
        elif fault == "wrong-content":
            numbered[2] = "3→different"
        response = "\n".join(numbered)
        if fault == "truncated":
            response = "Warning: truncated output (original token count: 123)\nTotal output lines: 5\n\n" + response
        elif fault == "plain":
            response = content
        elif fault == "wrapped-plain":
            response = {"stdout": content, "interrupted": False}
        elif fault == "text-file":
            response = {"file": content}
    first_read.mark(
        {"session_id": "one", "tool_name": "Read", "tool_input": {"path": str(side)}, "tool_response": response}
    )
    assert not first_read.marker_path("one").exists()


@pytest.mark.feature("first-read-full-brief")
def test_changed_saved_file_never_marks(tmp_path: Path) -> None:
    side = _saved_brief(tmp_path)
    side.write_text("")
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Read",
            "tool_input": {"path": str(side)},
            "tool_response": "Read failed",
        }
    )
    assert not first_read.marker_path("one").exists()


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize("field", ["startLine", "numLines", "totalLines", "limit"])
def test_single_line_read_requires_integer_counts(tmp_path: Path, field: str) -> None:
    side = _saved_brief(tmp_path)
    content = "Seat eng-1@proof.\n"
    side.write_text(content)
    file: dict[str, Any] = {"content": content, "startLine": 1, "numLines": 1, "totalLines": 1}
    args: dict[str, Any] = {"file_path": str(side)}
    if field == "limit":
        args[field] = True
    else:
        file[field] = True
    first_read.mark({"session_id": "one", "tool_name": "Read", "tool_input": args, "tool_response": {"file": file}})
    assert not first_read.marker_path("one").exists()


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("example", ["literal", "process-warning", "process-persisted"])
def test_literal_transport_examples_in_full_brief_remain_readable(tmp_path: Path, saved: bool, example: str) -> None:
    content = (
        "Seat eng-1@proof.\nHandoff:\nnone\nCulture:\n"
        "The learned note quotes <persisted-output> as an example.\n"
        "Warning: truncated output (original token count: 51981)\nTotal output lines: 740\n\n"
        "The rest of the complete brief.\n"
    )
    if example != "literal":
        content = (
            "Seat eng-1@proof.\nCulture:\nExample from an earlier investigation:\n"
            "Process exited with code 0\nFinal output:\n"
            + (
                "<persisted-output>\nExample only.\n"
                if example == "process-persisted"
                else "Warning: truncated output (original token count: 123)\n"
            )
        )
    if saved:
        side = _saved_brief(tmp_path, content=content)
        assert _decision("Read", {"file_path": str(side)}).allowed
        first_read.mark(
            {
                "session_id": "one",
                "tool_name": "Read",
                "tool_input": {"file_path": str(side)},
                "tool_response": "\n".join(f"{number}→{line}" for number, line in enumerate(content.splitlines(), 1)),
            }
        )
    else:
        first_read.mark(
            {
                "session_id": "one",
                "tool_name": "Bash",
                "tool_input": {"command": "agentihooks seat brief"},
                "tool_response": content,
            }
        )
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize("separator", ["Output", "Final output"])
@pytest.mark.parametrize("prefix", ["persisted", "truncated"])
def test_shell_transport_preview_keeps_session_unread(tmp_path: Path, separator: str, prefix: str) -> None:
    side = tmp_path / "tool-results" / "brief.txt"
    side.parent.mkdir()
    side.write_text("Seat eng-1@proof.\n")
    body = (
        f"<persisted-output>\nOutput too large. Full output saved to: {side}\n\nPreview (first 2KB):\nSeat eng-1@proof."
        if prefix == "persisted"
        else "Warning: truncated output (original token count: 123)\nTotal output lines: 5\n\nSeat eng-1@proof.\n"
    )
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": f"Process exited with code 0\n{separator}:\n\n{body}",
        }
    )
    assert not first_read.marker_path("one").exists()
    if prefix == "persisted":
        assert _decision("Read", {"file_path": str(side)}).allowed


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize("separator", ["Output", "Final output"])
def test_truncated_brief_quoting_a_transcript_keeps_session_unread(separator: str) -> None:
    transcript = f"Process exited with code 0\n{separator}:\n"
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": transcript
            + "Warning: truncated output (original token count: 123)\nTotal output lines: 9\n\n"
            + "Seat eng-1@proof.\nCulture:\nExample from an earlier investigation:\n"
            + transcript
            + "done\n",
        }
    )
    assert not first_read.marker_path("one").exists()


@pytest.mark.feature("first-read-full-brief")
@pytest.mark.parametrize("fault", ["missing", "foreign-folder", "invalid-header", "truncated"])
def test_saved_recovery_requires_readable_brief_output(tmp_path: Path, fault: str) -> None:
    side = tmp_path / ("other" if fault == "foreign-folder" else "tool-results") / "brief.txt"
    side.parent.mkdir()
    contents = {
        "invalid-header": "store failed\n",
        "truncated": "Warning: truncated output (original token count: 123)\nTotal output lines: 1\n\nSeat eng-1@proof.\n",
    }
    if fault != "missing":
        side.write_text(contents.get(fault, "Seat eng-1@proof.\n"))
    first_read.mark(
        {
            "session_id": "one",
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": {"exit_code": 0, "persistedOutputPath": str(side)},
        }
    )
    assert not first_read.marker_path("one").exists()
    assert not _decision("Read", {"file_path": str(side)}).allowed


@pytest.mark.feature("first-read-full-brief")
def test_compaction_clears_only_its_pending_brief(tmp_path: Path) -> None:
    one = _saved_brief(tmp_path)
    two = _saved_brief(tmp_path, "two")
    first_read.reset({"session_id": "one", "source": "compact"})
    assert not _decision("Read", {"file_path": str(one)}).allowed
    assert _decision("Read", {"file_path": str(two)}, "two").allowed
    pending = first_read.marker_path("two").parent / ".pending"
    assert sorted(path.name for path in pending.iterdir()) == ["two"]
    assert (pending / "two").read_text() == str(two.resolve())
