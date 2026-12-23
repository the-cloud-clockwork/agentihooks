"""Hook state kept in a file: its lifetime, its pruning and a disk that refuses it."""

import os
import time
from pathlib import Path

import pytest

from hooks import config, state_file

pytestmark = pytest.mark.unit

TTL = 60.0


@pytest.fixture
def folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    return tmp_path / state_file.FOLDER / "counts"


def keep(session_id: str, **fields: int) -> None:
    state_file.update("counts", session_id, TTL, lambda kept: kept.update(fields))


def aged(folder: Path, seconds: float) -> None:
    for path in folder.glob("*.*"):
        os.utime(path, (time.time() - seconds, time.time() - seconds))


@pytest.mark.feature("hook-state-without-redis")
def test_a_change_adds_to_what_the_session_kept_and_leaves_others_alone(folder: Path) -> None:
    keep("s1", a=1)
    keep("s1", b=2)
    keep("s2/agent", a=9)
    assert state_file.read("counts", "s1", TTL) == {"a": 1, "b": 2}
    assert state_file.read("counts", "s2/agent", TTL) == {"a": 9}
    assert state_file.read("others", "s1", TTL) == {}
    state_file.drop("counts", "s1")
    state_file.drop("counts", "s1")
    assert state_file.read("counts", "s1", TTL) == {}
    assert state_file.read("counts", "s2/agent", TTL) == {"a": 9}


@pytest.mark.feature("hook-state-without-redis")
def test_a_state_ends_its_lifetime_after_the_last_write(folder: Path) -> None:
    keep("s1", a=1)
    aged(folder, TTL - 10)
    assert state_file.read("counts", "s1", TTL) == {"a": 1}
    keep("s1", b=2)
    aged(folder, TTL + 1)
    assert state_file.read("counts", "s1", TTL) == {}
    keep("s1", c=3)
    assert state_file.read("counts", "s1", TTL) == {"c": 3}


@pytest.mark.feature("hook-state-without-redis")
def test_a_write_removes_the_states_that_ended(folder: Path) -> None:
    keep("s1", a=1)
    (folder / "left.123.tmp").write_text("{")
    aged(folder, TTL + 1)
    keep("s2", a=1)
    assert len(list(folder.glob("*.*"))) == 1


@pytest.mark.feature("hook-state-without-redis")
@pytest.mark.parametrize("damaged", ["", "{", "[1]", "null"])
def test_a_damaged_state_reads_as_empty_and_is_written_again(folder: Path, damaged: str) -> None:
    keep("s1", a=1)
    for path in folder.glob("*.json"):
        path.write_text(damaged)
    assert state_file.read("counts", "s1", TTL) == {}
    keep("s1", b=2)
    assert state_file.read("counts", "s1", TTL) == {"b": 2}


@pytest.mark.feature("hook-state-without-redis")
def test_a_disk_that_refuses_the_state_never_fails_the_hook(folder: Path) -> None:
    folder.parent.write_text("a file where the folder belongs")
    keep("s1", a=1)
    state_file.drop("counts", "s1")
    assert state_file.read("counts", "s1", TTL) == {}
