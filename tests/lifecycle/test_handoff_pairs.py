import os
import time
from pathlib import Path

import pytest
from hooks.lifecycle.handoff_pairs import sweep_pairs

from hooks.lifecycle import run
from hooks.lifecycle.lease import add_holder
from hooks.lifecycle.liveness import Snapshot
from hooks.lifecycle.model import Holder, Root

from .conftest import process

pytestmark = pytest.mark.unit

SESSION = "0a1b2c3d-0000-4000-8000-000000000001"
DAY = 86400
STATE = ("compaction-handoff", "compaction-gate", "compaction-prepare")


def snap(live: tuple[str, ...] = ()) -> Snapshot:
    return Snapshot("boot-1", 99999.0, time.time(), {}, (), dict(enumerate(live, 4000)))


def roots(tmp_path: Path, idle_days: float = 7) -> list[Root]:
    return [Root("scratchpad", str(tmp_path / "scratchpad"), "scratch", idle_days)]


def laid(tmp_path: Path, age_days: float, folder: str = "session-0a1b2c3d", session: str = SESSION) -> Path:
    pair = tmp_path / "scratchpad" / "agentihooks" / "rig-expert-22" / folder
    pair.mkdir(parents=True, exist_ok=True)
    stamp = time.time() - age_days * DAY
    for name in ("compaction-handoff.md", "compaction-handoff.json", "compaction-handoff.orders.jsonl"):
        (pair / name).write_text("kept")
        os.utime(pair / name, (stamp, stamp))
    os.utime(pair, (stamp, stamp))
    for name in STATE:
        (tmp_path / "state" / name).mkdir(parents=True, exist_ok=True)
        (tmp_path / "state" / name / session).write_text(str(pair) if name == STATE[0] else "0")
    return pair


def state(tmp_path: Path, session: str = SESSION) -> list[bool]:
    return [(tmp_path / "state" / name / session).exists() for name in STATE]


@pytest.mark.feature("compaction-handoff")
def test_the_sweep_takes_the_pair_the_pin_and_the_gate_files_of_an_ended_session_left_idle(tmp_path: Path) -> None:
    pair = laid(tmp_path, age_days=8)

    told = sweep_pairs(snap(), tmp_path / "state", roots(tmp_path))
    assert told == [{"session": SESSION, "path": str(pair), "action": "would remove"}]
    assert pair.is_dir() and state(tmp_path) == [True, True, True]

    done = sweep_pairs(snap(), tmp_path / "state", roots(tmp_path), act=True)

    assert done == [{"session": SESSION, "path": str(pair), "action": "removed"}]
    assert not pair.exists() and pair.parent.is_dir()
    assert state(tmp_path) == [False, False, False]


@pytest.mark.feature("compaction-handoff")
def test_the_sweep_never_takes_the_pair_of_a_live_session(tmp_path: Path) -> None:
    pair = laid(tmp_path, age_days=30)

    assert sweep_pairs(snap(live=(SESSION,)), tmp_path / "state", roots(tmp_path), act=True) == []
    assert pair.is_dir() and state(tmp_path) == [True, True, True]


@pytest.mark.feature("compaction-handoff")
def test_the_sweep_never_takes_the_pair_of_a_session_whose_process_holds_the_lease(tmp_path: Path) -> None:
    pair = laid(tmp_path, age_days=30)
    add_holder(pair.parent, "scratch", Holder(SESSION, 4242, 100, "boot-1"), time.time() - 30 * DAY)
    add_holder(pair.parent, "scratch", Holder("9f9f9f9f-0000-4000-8000-000000000002", 4343, 100, "boot-1"), 0.0)
    table = {4242: process(4242), 4343: process(4343)}
    running = Snapshot("boot-1", 99999.0, time.time(), table, (), {})
    ended = Snapshot("boot-1", 99999.0, time.time(), {4343: process(4343)}, (), {})

    assert sweep_pairs(running, tmp_path / "state", roots(tmp_path), act=True) == []
    assert pair.is_dir() and state(tmp_path) == [True, True, True]
    assert len(sweep_pairs(ended, tmp_path / "state", roots(tmp_path), act=True)) == 1
    assert not pair.exists()


@pytest.mark.feature("compaction-handoff")
def test_the_sweep_leaves_a_pair_written_within_the_idle_days_of_its_root(tmp_path: Path) -> None:
    pair = laid(tmp_path, age_days=6)

    assert sweep_pairs(snap(), tmp_path / "state", roots(tmp_path), act=True) == []
    assert pair.is_dir() and state(tmp_path) == [True, True, True]
    assert len(sweep_pairs(snap(), tmp_path / "state", roots(tmp_path, idle_days=5), act=True)) == 1
    assert not pair.exists()


@pytest.mark.feature("compaction-handoff")
def test_the_sweep_drops_the_pin_and_the_gate_files_of_a_pair_that_is_gone(tmp_path: Path) -> None:
    pair = laid(tmp_path, age_days=0)
    for file in pair.iterdir():
        file.unlink()
    pair.rmdir()

    done = sweep_pairs(snap(), tmp_path / "state", roots(tmp_path), act=True)

    assert done == [{"session": SESSION, "path": str(pair), "action": "removed"}]
    assert state(tmp_path) == [False, False, False]


@pytest.mark.feature("compaction-handoff")
def test_the_sweep_removes_no_folder_that_does_not_carry_the_name_of_the_session(tmp_path: Path) -> None:
    shared = laid(tmp_path, age_days=30, folder="shared-notes")
    (shared / "notes.md").write_text("of another agent")

    sweep_pairs(snap(), tmp_path / "state", roots(tmp_path), act=True)

    assert (shared / "notes.md").read_text() == "of another agent"
    assert not (shared / "compaction-handoff.json").exists()
    assert state(tmp_path) == [False, False, False]


@pytest.mark.feature("compaction-handoff")
def test_the_sweep_keeps_to_its_scope_and_survives_a_pin_it_cannot_read(tmp_path: Path) -> None:
    pair = laid(tmp_path, age_days=30)
    (tmp_path / "state" / "compaction-handoff" / "a-folder").mkdir()

    assert sweep_pairs(snap(), tmp_path / "state", roots(tmp_path), scope=str(tmp_path / "elsewhere"), act=True) == []
    assert pair.is_dir()
    assert len(sweep_pairs(snap(), tmp_path / "state", roots(tmp_path), scope=str(pair.parent), act=True)) == 1


@pytest.mark.feature("compaction-handoff")
def test_the_hourly_sweep_reports_the_compaction_handoffs_it_took(tmp_path: Path) -> None:
    pair = laid(tmp_path, age_days=8)
    scope = str(tmp_path / "scratchpad")

    report = run.sweep(roots(tmp_path), snap(), tmp_path / "state", scope=scope, act=True)

    assert report["compaction_handoffs"] == [{"session": SESSION, "path": str(pair), "action": "removed"}]
    assert not pair.exists() and pair.parent.is_dir()
