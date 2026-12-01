"""A ledger watch exits cleanly once the session that started it is gone, also when only its shell is left and init
adopted that shell, when a later process took the session's pid and when nobody reads its output any more; it keeps
running when it started with parent 1 and when its live session cannot be read."""

import functools
import os
import shutil
import sys
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TextIO

import pytest

from hooks.context import account_sessions
from scripts.swarm_ledger import storage, watch_ledger

SLUG = "watchorphan-2026-01-01"
SESSION = 4100
SHELL = 4200
FIRST_TWO = ['OPERATOR rev=4 note added [n-4]: "note 4"', 'OPERATOR rev=5 note added [n-5]: "note 5"']


def ledger(rev: int) -> dict[str, Any]:
    events = [
        {"rev": n, "by": "operator", "kind": "note added", "id": f"n-{n}", "text": f"note {n}"}
        for n in range(4, rev + 1)
    ]
    return {"tasks": [], "_meta": {"rev": rev, "events": events, "members": {}}}


def snapshot(rev: int, cursor: str) -> tuple[str, dict[str, Any], str]:
    return "snapshot", {"ledger": ledger(rev)}, cursor


def process(root: Path, pid: int, comm: str, ppid: int, start: int = 100) -> None:
    """Write one process into a fake /proc: its command name, its parent and its start time, field 22 of its stat."""
    folder = root / str(pid)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "comm").write_text(f"{comm}\n")
    (folder / "stat").write_text(f"{pid} ({comm}) S {ppid} {' '.join(['0'] * 17)} {start}\n")


def hosted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A fake /proc where the watch runs in a shell under a claude session, as under a Monitor, read by the session
    lookup; its root."""
    root = tmp_path / "proc"
    process(root, SESSION, "claude", 1)
    process(root, SHELL, "bash", SESSION)
    monkeypatch.setattr(os, "getppid", lambda: SHELL)
    monkeypatch.setattr(account_sessions, "agent_pid", functools.partial(account_sessions.agent_pid, proc=root))
    monkeypatch.setattr(watch_ledger, "PROC", root)
    return root


def recycled(root: Path) -> None:
    """The session exits and init adopts its shell, which keeps the watch as its child."""
    shutil.rmtree(root / str(SESSION), ignore_errors=True)
    process(root, SHELL, "bash", 1)


def watched(monkeypatch: pytest.MonkeyPatch, *flags: str, nap: Callable[[], None] = lambda: None) -> list[float]:
    """Point main at a ledger that exists, with no credential to fetch; the waits main sleeps, in order, each one
    running nap first."""
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        assert len(sleeps) <= 20, "the watch kept retrying"
        nap()

    monkeypatch.setattr(storage, "default", lambda: types.SimpleNamespace(exists=lambda slug: True))
    monkeypatch.setattr(watch_ledger, "credentials", lambda slug: {})
    monkeypatch.setattr(watch_ledger, "time", types.SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(sys, "argv", ["watch_ledger.py", SLUG, "--since-rev", "3", "--interval", "0.5", *flags])
    return sleeps


def scripted(outcomes: list[Any], cursors: list[str | None]) -> Callable[..., Iterator[Any]]:
    """A stream that, per connect, raises the next exception or yields the next frames, recording its cursor."""
    pending = iter(outcomes)

    def stream(slug: str, cursor: str | None = None, headers: dict[str, str] | None = None) -> Iterator[Any]:
        cursors.append(cursor)
        outcome = next(pending)
        if isinstance(outcome, BaseException):
            raise outcome
        yield from outcome

    return stream


def operator_lines(out: str) -> list[str]:
    return [text for text in out.splitlines() if text.startswith("OPERATOR")]


def stopped(out: str) -> list[str]:
    return [text for text in out.splitlines() if text.startswith("STOPPED ledger watch:")]


def deaf(monkeypatch: pytest.MonkeyPatch) -> TextIO:
    """Point stdout at a pipe whose reader has closed, as the Monitor socket is once its session is gone; that
    stream."""
    read, write = os.pipe()
    os.close(read)
    closed = os.fdopen(write, "w")
    monkeypatch.setattr(sys, "stdout", closed)
    return closed


def exit_flush(stream: TextIO) -> None:
    """Write, flush and close stream as the interpreter does at exit; raises when that flush would fail."""
    stream.write("exit flush\n")
    stream.flush()
    stream.close()


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_a_watch_whose_session_exits_between_passes_exits_cleanly_without_another_connect(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    root = hosted(monkeypatch, tmp_path)
    watched(monkeypatch, nap=lambda: recycled(root))
    cursors: list[str | None] = []
    outcomes = [[snapshot(5, "c-5")], [snapshot(6, "c-6")], SystemExit("the watch connected again")]
    monkeypatch.setattr(watch_ledger, "stream", scripted(outcomes, cursors))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    out = capsys.readouterr().out
    assert raised.value.code == 0
    assert cursors == [None]
    assert operator_lines(out) == FIRST_TWO
    assert stopped(out) == [f"STOPPED ledger watch: the session {SESSION} that started it is gone"]


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_a_watch_whose_session_exits_mid_stream_exits_before_taking_the_next_event(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    root = hosted(monkeypatch, tmp_path)
    watched(monkeypatch)
    cursors: list[str | None] = []

    def frames() -> Iterator[Any]:
        yield snapshot(5, "c-5")
        recycled(root)
        yield snapshot(6, "c-6")

    monkeypatch.setattr(watch_ledger, "stream", scripted([frames(), SystemExit("the watch connected again")], cursors))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    out = capsys.readouterr().out
    assert raised.value.code == 0
    assert cursors == [None]
    assert operator_lines(out) == FIRST_TWO
    assert len(stopped(out)) == 1


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_a_watch_whose_own_parent_exits_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    hosted(monkeypatch, tmp_path)
    watched(monkeypatch, nap=lambda: monkeypatch.setattr(os, "getppid", lambda: 1))
    cursors: list[str | None] = []
    outcomes = [[snapshot(5, "c-5")], SystemExit("the watch connected again")]
    monkeypatch.setattr(watch_ledger, "stream", scripted(outcomes, cursors))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    out = capsys.readouterr().out
    assert raised.value.code == 0
    assert cursors == [None]
    assert len(stopped(out)) == 1


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_a_named_watch_whose_session_exits_removes_its_beat_file_on_exit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    root = hosted(monkeypatch, tmp_path)
    watched(monkeypatch, "--as", "watcher", nap=lambda: recycled(root))
    exits: list[Callable[[], None]] = []
    monkeypatch.setattr(
        watch_ledger.atexit, "register", lambda handler, **kwargs: exits.append(lambda: handler(**kwargs))
    )
    monkeypatch.setattr(watch_ledger.signal, "signal", lambda *args: None)
    monkeypatch.setattr(watch_ledger.seen, "marks_for", lambda slug, environ=None: None)
    beat = watch_ledger.core.watch_path(SLUG, "watcher")
    beat.unlink(missing_ok=True)
    outcomes = [[snapshot(5, "c-5")], SystemExit("the watch connected again")]
    monkeypatch.setattr(watch_ledger, "stream", scripted(outcomes, []))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    assert raised.value.code == 0
    assert beat.exists()
    for handler in exits:
        handler()
    assert not beat.exists()
    assert len(stopped(capsys.readouterr().out)) == 1


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_a_watch_started_with_parent_one_keeps_running(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    hosted(monkeypatch, tmp_path)
    monkeypatch.setattr(os, "getppid", lambda: 1)
    sleeps = watched(monkeypatch)
    cursors: list[str | None] = []
    outcomes = [[snapshot(5, "c-5")], [snapshot(6, "c-6")], SystemExit("end of script")]
    monkeypatch.setattr(watch_ledger, "stream", scripted(outcomes, cursors))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    out = capsys.readouterr().out
    assert raised.value.code == "end of script"
    assert cursors == [None, "c-5", "c-6"]
    assert operator_lines(out)[-1] == 'OPERATOR rev=6 note added [n-6]: "note 6"'
    assert sleeps == [0.5, 0.5]
    assert stopped(out) == []


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_a_watch_whose_session_exits_with_nobody_reading_its_output_exits_cleanly_between_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = hosted(monkeypatch, tmp_path)
    streams: list[TextIO] = []

    def gone() -> None:
        recycled(root)
        streams.append(deaf(monkeypatch))

    watched(monkeypatch, nap=gone)
    cursors: list[str | None] = []
    outcomes = [[snapshot(5, "c-5")], SystemExit("the watch connected again")]
    monkeypatch.setattr(watch_ledger, "stream", scripted(outcomes, cursors))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    assert raised.value.code == 0
    assert cursors == [None]
    exit_flush(streams[0])


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_a_watch_whose_session_exits_mid_stream_with_nobody_reading_its_output_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = hosted(monkeypatch, tmp_path)
    watched(monkeypatch)
    streams: list[TextIO] = []
    cursors: list[str | None] = []

    def frames() -> Iterator[Any]:
        yield snapshot(5, "c-5")
        recycled(root)
        streams.append(deaf(monkeypatch))
        yield snapshot(6, "c-6")

    monkeypatch.setattr(watch_ledger, "stream", scripted([frames(), SystemExit("the watch connected again")], cursors))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    assert raised.value.code == 0
    assert cursors == [None]
    exit_flush(streams[0])


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_a_watch_keeps_running_while_its_live_session_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    root = hosted(monkeypatch, tmp_path)
    sleeps = watched(monkeypatch)
    cursors: list[str | None] = []

    def frames() -> Iterator[Any]:
        yield snapshot(5, "c-5")
        for name in ("comm", "stat"):
            (root / str(SESSION) / name).unlink()
            (root / str(SESSION) / name).mkdir()
        yield snapshot(6, "c-6")

    outcomes = [frames(), [snapshot(7, "c-7")], SystemExit("end of script")]
    monkeypatch.setattr(watch_ledger, "stream", scripted(outcomes, cursors))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    out = capsys.readouterr().out
    assert raised.value.code == "end of script"
    assert cursors == [None, "c-6", "c-7"]
    assert operator_lines(out)[-1] == 'OPERATOR rev=7 note added [n-7]: "note 7"'
    assert sleeps == [0.5, 0.5]
    assert stopped(out) == []


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_a_watch_stops_once_a_later_process_takes_its_session_pid(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    root = hosted(monkeypatch, tmp_path)
    watched(monkeypatch, nap=lambda: process(root, SESSION, "claude", 1, start=200))
    cursors: list[str | None] = []
    outcomes = [[snapshot(5, "c-5")], SystemExit("the watch connected again")]
    monkeypatch.setattr(watch_ledger, "stream", scripted(outcomes, cursors))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    out = capsys.readouterr().out
    assert raised.value.code == 0
    assert cursors == [None]
    assert stopped(out) == [f"STOPPED ledger watch: the session {SESSION} that started it is gone"]


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_the_session_start_time_is_read_past_a_command_name_holding_a_parenthesis_and_is_empty_once_it_is_gone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = hosted(monkeypatch, tmp_path)
    process(root, SESSION, "a) b (c", 1, start=300)
    assert watch_ledger.born(SESSION) == "300"
    recycled(root)
    assert watch_ledger.born(SESSION) == ""


@pytest.mark.feature("ledger-watch-exits-when-its-session-is-gone")
def test_the_session_start_time_is_read_past_a_command_name_the_kernel_cut_inside_a_character(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = hosted(monkeypatch, tmp_path)
    zeros = b" ".join([b"0"] * 17)
    (root / str(SESSION) / "stat").write_bytes(b"%d (watch-\xe2\x82) S 1 %s 300\n" % (SESSION, zeros))
    assert watch_ledger.born(SESSION) == "300"
