"""A ledger watch exits cleanly once the process that started it is gone, and keeps running when it was started with
parent 1."""

import sys
import types
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from scripts.swarm_ledger import storage, watch_ledger

SLUG = "watchorphan-2026-01-01"
STARTER = 4242


def ledger(rev: int) -> dict[str, Any]:
    events = [
        {"rev": n, "by": "operator", "kind": "note added", "id": f"n-{n}", "text": f"note {n}"}
        for n in range(4, rev + 1)
    ]
    return {"tasks": [], "_meta": {"rev": rev, "events": events, "members": {}}}


def snapshot(rev: int, cursor: str) -> tuple[str, dict[str, Any], str]:
    return "snapshot", {"ledger": ledger(rev)}, cursor


def parented(monkeypatch: pytest.MonkeyPatch, pid: int) -> dict[str, int]:
    """The parent process id main reads, held in a box a test can change while the watch runs."""
    parent = {"pid": pid}
    monkeypatch.setattr(watch_ledger.os, "getppid", lambda: parent["pid"])
    return parent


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


@pytest.mark.feature("ledger-watch-exits-when-its-parent-is-gone")
def test_a_watch_whose_parent_exits_between_passes_exits_cleanly_without_another_connect(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = parented(monkeypatch, STARTER)
    watched(monkeypatch, nap=lambda: parent.update(pid=1))
    cursors: list[str | None] = []
    outcomes = [[snapshot(5, "c-5")], [snapshot(6, "c-6")], SystemExit("the watch connected again")]
    monkeypatch.setattr(watch_ledger, "stream", scripted(outcomes, cursors))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    out = capsys.readouterr().out
    assert raised.value.code == 0
    assert cursors == [None]
    assert operator_lines(out) == [
        'OPERATOR rev=4 note added [n-4]: "note 4"',
        'OPERATOR rev=5 note added [n-5]: "note 5"',
    ]
    assert len(stopped(out)) == 1


@pytest.mark.feature("ledger-watch-exits-when-its-parent-is-gone")
def test_a_watch_whose_parent_exits_mid_stream_exits_before_taking_the_next_event(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = parented(monkeypatch, STARTER)
    watched(monkeypatch)
    cursors: list[str | None] = []

    def frames() -> Iterator[Any]:
        yield snapshot(5, "c-5")
        parent["pid"] = 1
        yield snapshot(6, "c-6")

    outcomes = [frames(), SystemExit("the watch connected again")]
    monkeypatch.setattr(watch_ledger, "stream", scripted(outcomes, cursors))
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    out = capsys.readouterr().out
    assert raised.value.code == 0
    assert cursors == [None]
    assert operator_lines(out) == [
        'OPERATOR rev=4 note added [n-4]: "note 4"',
        'OPERATOR rev=5 note added [n-5]: "note 5"',
    ]
    assert len(stopped(out)) == 1


@pytest.mark.feature("ledger-watch-exits-when-its-parent-is-gone")
def test_a_named_watch_whose_parent_exits_removes_its_beat_file_on_exit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = parented(monkeypatch, STARTER)
    watched(monkeypatch, "--as", "watcher", nap=lambda: parent.update(pid=1))
    exits: list[Callable[[], None]] = []
    monkeypatch.setattr(
        watch_ledger.atexit, "register", lambda handler, **kwargs: exits.append(lambda: handler(**kwargs))
    )
    monkeypatch.setattr(watch_ledger.signal, "signal", lambda *args: None)
    monkeypatch.setattr(watch_ledger.seen, "marks_for", lambda slug, environ=None: None)
    beat = watch_ledger.core.watch_path(SLUG, "watcher")
    beat.unlink(missing_ok=True)
    monkeypatch.setattr(
        watch_ledger, "stream", scripted([[snapshot(5, "c-5")], SystemExit("the watch connected again")], [])
    )
    with pytest.raises(SystemExit) as raised:
        watch_ledger.main()
    assert raised.value.code == 0
    assert beat.exists()
    for handler in exits:
        handler()
    assert not beat.exists()
    assert len(stopped(capsys.readouterr().out)) == 1


@pytest.mark.feature("ledger-watch-exits-when-its-parent-is-gone")
def test_a_watch_started_with_parent_one_keeps_running(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parented(monkeypatch, 1)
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
