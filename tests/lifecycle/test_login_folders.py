import json
import os
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks.lifecycle import login_folders, run
from hooks.lifecycle.liveness import Snapshot
from hooks.proc import Process

TALK = Path("projects") / "-work" / "talk.jsonl"
SHOWN = ("path", "action")


def later(seconds: float = 660, table: dict[int, Process] | None = None) -> Snapshot:
    return Snapshot("boot-1", 99999.0, time.time() + seconds, table or {}, (), {})


def write(path: Path, text: str, age: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


@pytest.fixture
def layout(tmp_path: Path) -> tuple[Path, Path, Path]:
    main, state, proc = tmp_path / "main", tmp_path / "state", tmp_path / "proc"
    for path in (main / "projects", main / "sessions", state / "claude-ai", proc):
        path.mkdir(parents=True)
    return main, state, proc


def linked(main: Path, state: Path, name: str) -> Path:
    home = state / "claude-ai" / name / "claude"
    write(home / ".claude.json", "{}")
    for shared in ("projects", "sessions"):
        (home / shared).symlink_to(main / shared)
    return home


def sweep(
    layout: tuple[Path, Path, Path], snap: Snapshot | None = None, *, act: bool = True, scope: str = ""
) -> list[tuple[object, ...]]:
    main, state, proc = layout
    found = login_folders.sweep_login_folders(snap or later(), state, scope, act, proc, main)
    return [tuple(item[key] for key in SHOWN) for item in found]


@pytest.mark.feature("login-folder-sweep")
def test_an_ended_old_copy_goes_once_its_conversations_are_in_the_shared_folder(
    layout: tuple[Path, Path, Path],
) -> None:
    main, state, _ = layout
    home = state / "claude-ai" / "quick_one_master" / "claude"
    write(home / "CLAUDE.md", "old text")
    write(home / TALK, "one\ntwo\n", age=50)
    write(main / TALK, "one\n", age=90)
    write(home / "projects" / "-work" / "only-here.jsonl", "mine\n")
    write(home / "projects" / "-work" / "behind.jsonl", "one\n", age=90)
    write(main / "projects" / "-work" / "behind.jsonl", "one\ntwo\n", age=50)
    (home / "projects" / "-work" / "link.jsonl").symlink_to(main / TALK)
    write(home / "sessions" / "1.json", "{}")
    write(home / "plans" / "next.md", "plan")
    write(home / "file-history" / "s1" / "a", "before")
    write(home.parent / "claude.sources.json", "[]")

    assert sweep(layout) == [(str(home), "removed")]

    assert not home.exists() and (home.parent / "owner.lock").is_file()
    assert (main / TALK).read_text() == "one\ntwo\n"
    assert (main / "projects" / "-work" / "only-here.jsonl").read_text() == "mine\n"
    assert (main / "projects" / "-work" / "behind.jsonl").read_text() == "one\ntwo\n"
    assert not (main / "projects" / "-work" / "link.jsonl").exists()
    assert (main / "sessions" / "1.json").read_text() == "{}"
    assert (main / "plans" / "next.md").read_text() == "plan"
    assert (main / "file-history" / "s1" / "a").read_text() == "before"
    [logged] = [json.loads(line) for line in (state / login_folders.LOG).read_text().splitlines()]
    assert (logged["path"], logged["action"]) == (str(home), "removed") and logged["bytes"] > 0


@pytest.mark.feature("login-folder-sweep")
def test_removing_a_linked_folder_leaves_what_it_links_to(layout: tuple[Path, Path, Path]) -> None:
    main, state, _ = layout
    home = linked(main, state, "s_1")
    write(main / TALK, "kept\n")
    write(main / "rules" / "one.md", "rule")
    (home / "rules").symlink_to(main / "rules")

    assert sweep(layout) == [(str(home), "removed")]

    assert not home.exists() and (home.parent / "owner.lock").is_file()
    assert (main / TALK).read_text() == "kept\n"
    assert (main / "rules" / "one.md").read_text() == "rule"


@pytest.mark.feature("login-folder-sweep")
def test_a_folder_a_live_process_runs_on_stays_and_its_set_aside_copy_goes(layout: tuple[Path, Path, Path]) -> None:
    main, state, proc = layout
    live = linked(main, state, "s_live")
    aside = live.parent / "copy-17"
    write(aside / TALK, "older\n")
    write(proc / "41" / "environ", f"A=1\0CLAUDE_CONFIG_DIR={live}\0")

    assert sweep(layout) == [(str(aside), "removed")]

    assert live.is_dir() and not aside.exists()
    assert (main / TALK).read_text() == "older\n"


@pytest.mark.feature("login-folder-sweep")
def test_a_folder_a_process_only_names_in_its_arguments_stays(layout: tuple[Path, Path, Path]) -> None:
    main, state, _ = layout
    home = linked(main, state, "s_named")
    process = Process(77, 1, 77, 77, 1, "S", "tool", ("tool", str(home / "x")))

    assert sweep(layout, later(table={77: process})) == []
    assert home.is_dir()


@pytest.mark.feature("login-folder-sweep")
def test_a_folder_built_for_a_launch_still_on_its_way_stays(layout: tuple[Path, Path, Path]) -> None:
    main, state, _ = layout
    home = linked(main, state, "s_new")

    assert sweep(layout, later(540)) == []
    assert home.is_dir()


@pytest.mark.feature("login-folder-sweep")
def test_a_session_that_starts_during_the_sweep_keeps_its_folder(
    layout: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    main, state, _ = layout
    home = linked(main, state, "s_race")
    seen = iter([[], [home.resolve()]])
    monkeypatch.setattr(login_folders, "live_homes", lambda proc: next(seen))

    assert sweep(layout) == []
    assert home.is_dir()


@pytest.mark.feature("login-folder-sweep")
def test_a_dry_run_only_reports(layout: tuple[Path, Path, Path]) -> None:
    main, state, _ = layout
    home = state / "claude-ai" / "s_old" / "claude"
    write(home / TALK, "mine\n")

    assert sweep(layout, act=False) == [(str(home), "would remove")]
    assert home.is_dir() and not (main / TALK).exists() and not (state / login_folders.LOG).exists()


@pytest.mark.feature("login-folder-sweep")
@pytest.mark.parametrize(("held", "shared"), [((3, 90), (1, 50)), ((1, 50), (3, 90))], ids=["held", "shared"])
def test_a_conversation_whose_newer_file_is_shorter_keeps_the_old_folder(
    layout: tuple[Path, Path, Path], held: tuple[int, int], shared: tuple[int, int]
) -> None:
    main, state, _ = layout
    home = state / "claude-ai" / "s_fork" / "claude"
    write(home / TALK, "line\n" * held[0], age=held[1])
    write(main / TALK, "line\n" * shared[0], age=shared[1])

    assert sweep(layout) == [(str(home), "error")]
    assert (home / TALK).read_text() == "line\n" * held[0]
    assert (main / TALK).read_text() == "line\n" * shared[0]


@pytest.mark.feature("login-folder-sweep")
def test_a_file_a_session_made_in_its_linked_folder_moves_to_the_main_folder(layout: tuple[Path, Path, Path]) -> None:
    main, state, _ = layout
    home = linked(main, state, "s_made")
    (home / "CLAUDE.md").symlink_to(write(main / "CLAUDE.md", "today"))
    write(home / "history.jsonl", "typed\n")
    write(home / "policy-limits.json", "{}")

    assert sweep(layout) == [(str(home), "removed")]
    assert (main / "history.jsonl").read_text() == "typed\n"
    assert not (main / "policy-limits.json").exists() and not (main / ".claude.json").exists()


@pytest.mark.feature("login-folder-sweep")
def test_a_folder_rebuilt_while_the_sweep_waits_for_its_lock_stays(
    layout: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    main, state, _ = layout
    home = linked(main, state, "s_rebuilt")
    snap = later()
    seen = iter([(snap.now - 700, 1), (snap.now - 5, 1)])
    monkeypatch.setattr(login_folders, "walk_stats", lambda path: next(seen))

    assert sweep(layout, snap) == []
    assert home.is_dir()


@pytest.mark.feature("login-folder-sweep")
def test_a_scope_elsewhere_and_a_missing_folder_sweep_nothing(layout: tuple[Path, Path, Path], tmp_path: Path) -> None:
    main, state, proc = layout
    home = linked(main, state, "s_1")

    assert sweep(layout, scope="/elsewhere") == []
    assert home.is_dir()
    assert login_folders.sweep_login_folders(later(), tmp_path / "none", "", True, proc, main) == []


@pytest.mark.feature("login-folder-sweep")
def test_the_hourly_sweep_reports_login_folders_with_its_scope_and_action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot = later()
    cleanup = Mock(return_value=[{"path": "/a", "action": "removed"}])
    monkeypatch.setattr(run, "sweep_login_folders", cleanup)
    monkeypatch.setattr(run, "sweep_codex_homes", Mock(return_value=[]))
    monkeypatch.setattr(run, "sweep_servers", Mock(return_value=[]))

    report = run.sweep([], snapshot, tmp_path, scope="/run", act=True)

    cleanup.assert_called_once_with(snapshot, tmp_path, "/run", True)
    assert report["login_folders"] == [{"path": "/a", "action": "removed"}]
