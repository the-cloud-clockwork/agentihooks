import threading
from pathlib import Path
from typing import Any

import pytest

from hooks.observability import agent_trace
from scripts import seat_brief
from scripts.gates import first_read
from scripts.gates.base import Call, Who

LINES = 361
PAGE = 208


@pytest.fixture(autouse=True)
def seated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "agentihooks"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@123-456")
    monkeypatch.delenv("AGENTIHOOKS_QUICK_SEAT", raising=False)


def _brief(lines: int = LINES, word: str = "note") -> str:
    notes = [f"{word} {number}: " + "x" * 300 for number in range(1, lines - 3)]
    return "\n".join(["Seat eng-7@proof.", "Handoff:", "none", "Learned notes:", *notes])


def _saved(
    tmp_path: Path, session: str = "one", content: str | bytes | None = None, folder: Path | None = None
) -> Path:
    side = (folder or tmp_path / "tool-results") / f"{session}.txt"
    side.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        side.write_bytes(content)
    else:
        side.write_text(_brief() if content is None else content)
    first_read.mark(
        {
            "session_id": session,
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": {"exit_code": 0, "persistedOutputPath": str(side)},
        }
    )
    return side


def _response(side: Path, first: int, count: int, shape: str = "structured") -> Any:
    lines = side.read_bytes().decode(errors="replace").splitlines()
    chunk = lines[first - 1 : first - 1 + count]
    if shape == "numbered":
        return "\n".join(f"{number:>6}→{line}" for number, line in enumerate(chunk, first))
    return {
        "type": "text",
        "file": {
            "filePath": str(side),
            "content": "\n".join(chunk),
            "numLines": len(chunk),
            "startLine": first,
            "totalLines": len(lines),
        },
    }


def _page(
    side: Path,
    first: int,
    count: int = PAGE,
    session: str = "one",
    shape: str = "structured",
    request: dict[str, Any] | None = None,
) -> None:
    args = {"file_path": str(side), "offset": first, "limit": count} if request is None else request
    first_read.mark(
        {
            "session_id": session,
            "tool_name": "Read",
            "tool_input": args,
            "tool_response": _response(side, first, count, shape),
        }
    )


def _decision(tool: str, args: dict[str, Any], session: str = "one") -> Any:
    return first_read.FirstRead().decide(
        Call(tool=tool, tool_input=args, session=session), Who(name="engineer@123-456", swarm="proof"), None
    )


def _read(session: str = "one") -> bool:
    return first_read.marker_path(session).is_file()


@pytest.mark.feature("first-read-paged-brief")
@pytest.mark.parametrize("shape", ["structured", "numbered"])
def test_saved_brief_larger_than_one_page_unlocks_after_its_last_page(tmp_path: Path, shape: str) -> None:
    side = _saved(tmp_path)
    assert len(side.read_text().splitlines()) == LINES
    record = first_read.marker_path("one").parent / ".ranges" / "one"
    _page(side, 1, shape=shape)
    assert not _read()
    assert record.is_file()
    assert not _decision("Write", {}).allowed
    _page(side, PAGE + 1, shape=shape)
    assert _read()
    assert not record.exists()
    assert _decision("Write", {}).allowed
    assert not _read("two")


@pytest.mark.feature("first-read-paged-brief")
def test_pages_read_in_any_order_unlock(tmp_path: Path) -> None:
    side = _saved(tmp_path)
    for first in (241, 1, 121):
        assert not _read()
        _page(side, first, 121)
    assert _read()


@pytest.mark.feature("first-read-paged-brief")
def test_overlapping_and_repeated_pages_unlock_once_every_line_is_covered(tmp_path: Path) -> None:
    side = _saved(tmp_path)
    for first, count in ((1, 150), (100, 150), (100, 150), (240, 100)):
        _page(side, first, count)
    assert not _read()
    _page(side, 300, 100)
    assert _read()


@pytest.mark.feature("first-read-paged-brief")
@pytest.mark.parametrize(
    "fault",
    [
        "gap",
        "mismatch",
        "offset",
        "limit",
        "over-limit",
        "foreign-session",
        "foreign-file",
        "wrong-total",
        "past-end",
        "no-content",
    ],
)
def test_pages_that_do_not_deliver_the_saved_lines_keep_the_session_unread(tmp_path: Path, fault: str) -> None:
    side = _saved(tmp_path)
    _saved(tmp_path, "two")
    _page(side, 1, 100)
    second: dict[str, Any] = {"first": 101 if fault != "gap" else 102, "count": LINES}
    response = _response(side, second["first"], second["count"])
    args: dict[str, Any] = {"file_path": str(side), "offset": second["first"]}
    session = "one"
    if fault == "mismatch":
        response["file"]["content"] = response["file"]["content"].replace("note 200:", "note 2000:")
    elif fault == "offset":
        args["offset"] = 100
    elif fault == "limit":
        args["limit"] = 50
    elif fault == "over-limit":
        args["limit"] = LINES - second["first"]
    elif fault == "no-content":
        del response["file"]["content"]
    elif fault == "foreign-session":
        session = "two"
    elif fault == "foreign-file":
        response["file"]["filePath"] = str(side.with_name("two.txt"))
    elif fault == "wrong-total":
        response["file"]["totalLines"] = LINES + 5
    elif fault == "past-end":
        response["file"].update(startLine=LINES + 1, numLines=1, content="")
        args["offset"] = LINES + 1
    first_read.mark({"session_id": session, "tool_name": "Read", "tool_input": args, "tool_response": response})
    assert not _read()
    assert not _read("two")


@pytest.mark.feature("first-read-paged-brief")
def test_refusal_names_the_saved_brief_and_accepts_pages(tmp_path: Path) -> None:
    side = _saved(tmp_path)
    _page(side, 1)
    refusal = _decision("Write", {})
    assert not refusal.allowed
    assert refusal.reason == (
        f"Read the full saved seat brief at {side} before using other tools. "
        "Read pages with offset and limit count once they cover every line."
    )
    assert _decision("Read", {"file_path": str(side), "offset": PAGE + 1, "limit": PAGE}).allowed
    assert not _decision("Bash", {"command": f"sed -n '1,5p' {side}"}).allowed


@pytest.mark.feature("first-read-paged-brief")
def test_compaction_clears_the_pages_already_read(tmp_path: Path) -> None:
    side = _saved(tmp_path)
    _page(side, 1)
    first_read.reset({"session_id": "one", "source": "compact"})
    _saved(tmp_path)
    _page(side, PAGE + 1)
    assert not _read()
    _page(side, 1)
    assert _read()


@pytest.mark.feature("first-read-paged-brief")
def test_a_changed_saved_brief_discards_pages_read_before_the_change(tmp_path: Path) -> None:
    side = _saved(tmp_path)
    _page(side, 1)
    side.write_text(_brief(word="entry"))
    _page(side, PAGE + 1)
    assert not _read()
    _page(side, 1)
    assert _read()


@pytest.mark.feature("first-read-paged-brief")
def test_parallel_pages_each_count(tmp_path: Path) -> None:
    side = _saved(tmp_path)
    readers = [threading.Thread(target=_page, args=(side, first, 50)) for first in range(1, LINES + 1, 50)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    assert _read()
    assert (first_read.marker_path("one").parent / ".ranges" / ".lock").is_file()


@pytest.mark.feature("first-read-paged-brief")
def test_a_last_page_of_one_line_completes_the_brief(tmp_path: Path) -> None:
    side = _saved(tmp_path)
    _page(side, 1, LINES - 1)
    assert not _read()
    _page(side, LINES, 1)
    assert _read()


@pytest.mark.feature("first-read-paged-brief")
def test_a_saved_brief_removed_before_its_page_keeps_the_session_unread(tmp_path: Path) -> None:
    side = _saved(tmp_path)
    response = _response(side, 1, LINES)
    side.unlink()
    first_read.mark(
        {"session_id": "one", "tool_name": "Read", "tool_input": {"file_path": str(side)}, "tool_response": response}
    )
    assert not _read()


@pytest.mark.feature("first-read-paged-brief")
def test_pages_of_an_earlier_saved_brief_do_not_count_toward_a_new_one(tmp_path: Path) -> None:
    side = _saved(tmp_path)
    _page(side, 1)
    again = _saved(tmp_path, folder=tmp_path / "again" / "tool-results")
    _page(again, PAGE + 1)
    assert not _read()
    _page(again, 1)
    assert _read()


@pytest.mark.feature("first-read-paged-brief")
def test_a_saved_brief_with_bytes_outside_utf8_unlocks(tmp_path: Path) -> None:
    side = _saved(tmp_path, content=_brief().encode().replace(b"note 7:", b"note \xff7:"))
    _page(side, 1)
    _page(side, PAGE + 1)
    assert _read()


@pytest.mark.feature("first-read-saved-brief-reader")
@pytest.mark.parametrize(
    ("folder", "accepted"),
    [("tool-results", True), ("gate-briefs", True), ("other", False), ("tool-results/nested", False)],
)
def test_the_gate_reads_saved_briefs_only_from_tool_results_or_its_own_folder(
    tmp_path: Path, folder: str, accepted: bool
) -> None:
    where = first_read.marker_path("one").parent / ".briefs" if folder == "gate-briefs" else tmp_path / folder
    side = _saved(tmp_path, folder=where)
    assert _decision("Read", {"file_path": str(side)}).allowed is accepted
    _page(side, 1, LINES)
    assert _read() is accepted


@pytest.mark.feature("first-read-saved-brief-reader")
def test_a_brief_saved_outside_the_accepted_folders_is_not_rendered_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def render(*_: object) -> int:
        raise AssertionError("only a truncated Codex brief is rendered again")

    monkeypatch.setattr(seat_brief, "main", render)
    _saved(tmp_path, folder=tmp_path / "other")
    assert _decision("Write", {}).reason == first_read.REASON


@pytest.mark.feature("first-read-saved-brief-reader")
def test_the_gate_reads_saved_briefs_without_the_trace_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise AssertionError("the first read gate must not read through the trace module")

    monkeypatch.setattr(agent_trace, "_persisted_result", refuse)
    side = _saved(tmp_path)
    _page(side, 1)
    _page(side, PAGE + 1)
    assert _read()
