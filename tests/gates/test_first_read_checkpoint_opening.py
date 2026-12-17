"""A master seat's brief opens with its checkpoint block; the first read gate still reads it as a seat brief."""

import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import seat_brief
from scripts.gates import first_read
from scripts.gates.base import Call, Who
from scripts.seat_brief import sources
from scripts.swarm import runtime
from tests.gates.test_first_read_executor import run_hook

PAGE = 20
TRUNCATION = "Warning: truncated output (original token count: 51981)\nTotal output lines: 740\n\n"
READS = sources.Reads("agentihooks swarm proof culture show")
QUICK = "eng-1 of quick swarm quick-0a1b2c3d"


@pytest.fixture(autouse=True)
def seated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "agentihooks"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "master@1")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.delenv("AGENTIHOOKS_QUICK_SEAT", raising=False)
    monkeypatch.setattr(runtime, "SWARM_HOME", tmp_path / "swarm")


def _printed(tmp_path: Path, seat: str = "master@proof", checkpoints: int = 2, canon: int = 30) -> str:
    """What agentihooks seat brief prints for the seat, its checkpoint records read from the scratch swarm home."""
    folder = tmp_path / "swarm" / "proof" / "master" / "checkpoints"
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(checkpoints):
        record = f"# Checkpoint {number}\n\n## Operator\nwords {number}\n\n## Master\nanswer {number}\n"
        (folder / f"2026-12-17T050{number}Z.md").write_text(record)
    learned = sources.Learned(canon=tuple(f"- canon: note {number}" for number in range(canon)))
    brief = sources.Brief(seat, "# Handoff v2\n\n## Intent\nFront door.", "Ship small.", "", learned, READS)
    return seat_brief.brief_text(brief, seat_brief.DEFAULT_MAX_BYTES) + "\n"


def _brief(response: Any, session: str = "one") -> None:
    first_read.mark(
        {
            "session_id": session,
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": response,
        }
    )


def _decide(tool: str, args: dict[str, Any]) -> Any:
    return first_read.FirstRead().decide(
        Call(tool=tool, tool_input=args, session="one"), Who(name="master@1", swarm="proof"), None
    )


@pytest.mark.feature("first-read-checkpoint-opening")
def test_a_saved_master_brief_becomes_pending_and_unlocks_after_paged_reads(tmp_path: Path) -> None:
    content = _printed(tmp_path)
    lines = content.splitlines()
    assert lines[0] == "Checkpoints:" and lines.index("Seat master@proof.") > 1 and len(lines) > PAGE
    side = tmp_path / "tool-results" / "b0l91ffxr.txt"
    side.parent.mkdir()
    side.write_text(content)
    saved = {
        "stdout": content[:300],
        "stderr": "",
        "interrupted": False,
        "isImage": False,
        "noOutputExpected": False,
        "persistedOutputPath": str(side),
        "persistedOutputSize": len(content.encode()),
    }
    command = {"tool_name": "Bash", "tool_input": {"command": "agentihooks seat brief"}}
    other = {"tool_name": "Bash", "tool_input": {"command": "git status"}}
    run_hook(tmp_path, "claude", "post", {**command, "tool_response": saved})
    marker = tmp_path / "ahome" / "first-read" / "proof-session"
    assert not marker.exists()
    assert run_hook(tmp_path, "claude", "pre", other)["block"] == (
        f"[condition pre-any-first_read.sh] Read the full saved seat brief at {side} before using other tools. "
        "Read pages with offset and limit count once they cover every line."
    )
    for first in range(1, len(lines) + 1, PAGE):
        assert not marker.exists()
        page = lines[first - 1 : first - 1 + PAGE]
        read = {"tool_name": "Read", "tool_input": {"file_path": str(side), "offset": first, "limit": PAGE}}
        assert run_hook(tmp_path, "claude", "pre", read)["block"] is None
        file = {
            "filePath": str(side),
            "content": "\n".join(page),
            "startLine": first,
            "numLines": len(page),
            "totalLines": len(lines),
        }
        run_hook(tmp_path, "claude", "post", {**read, "tool_response": {"type": "text", "file": file}})
    assert marker.read_text() == "1"
    assert run_hook(tmp_path, "claude", "pre", other)["block"] is None


@pytest.mark.feature("first-read-checkpoint-opening")
@pytest.mark.parametrize(
    ("seat", "checkpoints", "opening"),
    [
        ("master@proof", 2, "Checkpoints:\n# Checkpoint 1\n"),
        ("master@proof", 0, "Seat master@proof.\nCulture:\n"),
        ("eng-1@proof", 2, "Seat eng-1@proof.\nCulture:\n"),
        (QUICK, 0, f"Seat {QUICK}.\nCulture:\n"),
    ],
)
def test_every_brief_the_printer_prints_marks_as_plain_output(
    tmp_path: Path, seat: str, checkpoints: int, opening: str
) -> None:
    content = _printed(tmp_path, seat, checkpoints)
    assert content.startswith(opening)
    _brief(content)
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-checkpoint-opening")
@pytest.mark.parametrize(
    "first",
    ["Checkpoints", "checkpoints:", "Checkpoints: ", " Checkpoints:", "Checkpoints:x", "notes\nCheckpoints:"],
)
def test_a_line_that_only_resembles_the_checkpoint_header_is_not_a_brief(tmp_path: Path, first: str) -> None:
    content = _printed(tmp_path).replace("Checkpoints:", first, 1)
    side = tmp_path / "tool-results" / "near.txt"
    side.parent.mkdir()
    side.write_text(content)
    _brief(content)
    _brief({"exit_code": 0, "persistedOutputPath": str(side)}, "two")
    assert not first_read.marker_path("one").exists()
    assert not (first_read.marker_path("two").parent / ".pending" / "two").exists()


@pytest.mark.feature("first-read-checkpoint-opening")
@pytest.mark.parametrize("shape", ["record", "notice"])
def test_a_saved_master_brief_is_pending_in_either_result_shape(tmp_path: Path, shape: str) -> None:
    content = _printed(tmp_path)
    side = tmp_path / "tool-results" / "brief.txt"
    side.parent.mkdir()
    side.write_text(content)
    notice = f"<persisted-output>\nOutput too large (69.8KB). Full output saved to: {side}\n\nPreview (first 2KB):\n"
    response: Any = {
        "record": {"stdout": content[:300], "stderr": "", "interrupted": False, "persistedOutputPath": str(side)},
        "notice": {"stdout": notice + content[:300] + "\n...\n</persisted-output>", "stderr": "", "interrupted": False},
    }[shape]
    _brief(response)
    assert not first_read.marker_path("one").exists()
    assert not _decide("Bash", {"command": "git status"}).allowed
    assert _decide("Bash", {"command": "git status"}).reason.startswith(f"Read the full saved seat brief at {side} ")
    read = {"file_path": str(side)}
    assert _decide("Read", read).allowed
    lines = content.splitlines()
    file = {"filePath": str(side), "content": content, "startLine": 1, "numLines": len(lines), "totalLines": len(lines)}
    first_read.mark(
        {"session_id": "one", "tool_name": "Read", "tool_input": read, "tool_response": {"type": "text", "file": file}}
    )
    assert first_read.marker_path("one").read_text() == "1"


@pytest.mark.feature("first-read-checkpoint-opening")
def test_a_truncated_codex_master_brief_without_its_seat_line_is_rendered_whole_and_unlocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = _printed(tmp_path)

    def render(argv: list[str], environ: Any = None) -> int:
        assert argv == ["brief"]
        sys.stdout.write(content)
        return 0

    monkeypatch.setattr(seat_brief, "main", render)
    head = content[: content.index("Seat master@proof.")]
    cut = TRUNCATION + head + "\n…180000 tokens truncated…\n" + content[-40:]
    assert cut.startswith(TRUNCATION + "Checkpoints:\n") and "Seat master@proof." not in cut
    _brief(cut)
    saved = first_read.marker_path("one").parent / ".briefs" / "one"
    assert saved.read_text() == content
    assert not first_read.marker_path("one").exists()
    refusal = _decide("Bash", {"command": "git status"})
    assert not refusal.allowed
    assert refusal.reason.startswith(f"Read the full saved seat brief at {saved} before using other tools. Print it ")
    command = f"cat {saved}"
    assert _decide("Bash", {"command": command}).allowed
    first_read.mark(
        {"session_id": "one", "tool_name": "Bash", "tool_input": {"command": command}, "tool_response": content}
    )
    assert first_read.marker_path("one").read_text() == "1"
