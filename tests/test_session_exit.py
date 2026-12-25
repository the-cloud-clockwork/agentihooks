"""The record a session leaves when it exits: the end of its screen, and what stood in its input line."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import session_exit

pytestmark = pytest.mark.unit
RULE = "─" * 40


def _record(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, line: str) -> dict[str, Any]:
    styled = f"● Done.\n{RULE}\n❯ {line}\n{RULE}\n"
    plain = styled.replace("\x1b[2m", "").replace("\x1b[22m", "")

    def run(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        assert argv[1:4] == ["pane", "read", "w1:p1"]
        return subprocess.CompletedProcess(argv, 0, styled if "ansi" in argv else plain, "")

    monkeypatch.setattr("scripts.herdr_host.binary", lambda: "/bin/herdr")
    monkeypatch.setattr(subprocess, "run", run)
    path = tmp_path / "exits" / "master.json"
    session_exit.record_exit(path, 143, "claude", "master", {"HERDR_PANE_ID": "w1:p1"})
    return json.loads(path.read_text())


@pytest.mark.feature("session-exit-input-line")
def test_the_record_holds_the_screen_and_the_text_he_had_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = _record(monkeypatch, tmp_path, "Keep going")
    assert (record["input_text"], record["input_suggestion"]) == ("Keep going", "")
    assert "❯ Keep going" in record["pane_tail"]
    assert record["pane_error"] == ""


@pytest.mark.feature("session-exit-input-line")
def test_the_record_names_a_faint_suggestion_as_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    record = _record(monkeypatch, tmp_path, "\x1b[2mKeep going\x1b[22m")
    assert (record["input_text"], record["input_suggestion"]) == ("", "Keep going")


@pytest.mark.feature("session-exit-input-line")
def test_the_record_of_a_pane_that_cannot_be_read_says_why(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("scripts.herdr_host.binary", lambda: None)
    path = tmp_path / "master.json"
    session_exit.record_exit(path, 1, "claude", "master", {"HERDR_PANE_ID": "w1:p1"})
    record = json.loads(path.read_text())
    assert record["pane_error"] == "herdr is not installed"
    assert (record["pane_tail"], record["input_text"], record["input_suggestion"]) == ("", "", "")
