"""What counts as the operator's unsent text in the input line of a master's pane."""

import subprocess
from importlib import import_module
from typing import Any

import pytest

pytestmark = pytest.mark.unit
RULE = "─" * 40
FAINT, PLAIN = "\x1b[2m", "\x1b[22m"


def _box(line: str) -> str:
    return f"● Done.\n{RULE}\n❯ {line}\n{RULE}\n  ? for shortcuts\n"


CHOICE = "Do you want to proceed?\n❯ 1. Yes\n  2. No\n\nEnter to confirm\nEsc to cancel\n"


def _stands(monkeypatch: pytest.MonkeyPatch, answer: Any, gone: bool = False) -> bool:
    unsent: Any = import_module("scripts.swarm.unsent")
    herdr: Any = import_module("scripts.herdr_host")

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        assert argv[1:4] == ["pane", "read", "w1:p1"]
        assert options["timeout"] <= 5
        if isinstance(answer, Exception):
            raise answer
        code = 0 if isinstance(answer, str) else 1
        return subprocess.CompletedProcess(argv, code, answer or "", "no answer")

    monkeypatch.setattr(herdr, "binary", lambda: "/bin/herdr")
    monkeypatch.setattr(herdr, "gone", lambda pane_id, environ: gone)
    monkeypatch.setattr(subprocess, "run", run)
    return unsent.stands("w1:p1", {}, "sw")


@pytest.mark.feature("master-unsent-text-holds")
@pytest.mark.parametrize(
    ("screen", "stands"),
    [
        (_box("Keep going"), True),
        (_box("and the te"), True),
        (_box(""), False),
        (_box(f"{FAINT}Keep going{PLAIN}"), False),
        (_box("[swarm delivery] read your inbox"), False),
        (CHOICE, False),
        ("● Done.\n", False),
    ],
    ids=["written", "half-written", "empty", "faint-suggestion", "swarm-delivery", "choice", "no-input-line"],
)
def test_only_text_he_wrote_counts(monkeypatch: pytest.MonkeyPatch, screen: str, stands: bool) -> None:
    assert _stands(monkeypatch, screen) is stands


@pytest.mark.feature("master-unsent-text-holds")
@pytest.mark.parametrize("answer", [None, subprocess.TimeoutExpired("herdr", 5), OSError("no fork")])
def test_a_pane_that_cannot_be_read_counts(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    assert _stands(monkeypatch, answer)


@pytest.mark.feature("master-unsent-text-holds")
def test_a_pane_herdr_no_longer_has_holds_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not _stands(monkeypatch, None, gone=True)


@pytest.mark.feature("master-unsent-text-holds")
def test_a_herdr_that_hangs_is_asked_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _stands(monkeypatch, subprocess.TimeoutExpired("herdr", 5), gone=True)


@pytest.mark.feature("master-unsent-text-holds")
def test_a_computer_without_herdr_and_a_master_without_a_pane_hold_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    unsent: Any = import_module("scripts.swarm.unsent")
    monkeypatch.setattr("scripts.herdr_host.binary", lambda: None)
    assert not unsent.stands("w1:p1", {}, "sw")
    monkeypatch.setattr("scripts.herdr_host.binary", lambda: "/bin/herdr")
    assert not unsent.stands("", {}, "sw")
