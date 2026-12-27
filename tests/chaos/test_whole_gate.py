from pathlib import Path
from typing import Any

import pytest

from tests.chaos import gate, power, starters
from tests.chaos.test_power_cut_gate import whole

pytestmark = pytest.mark.unit

AT_WORK = {"hub": 12.0, "endpoint": 41.0, "controller": 44.5, "worker": 47.0}


def with_starters(**changed: Any) -> dict[str, Any]:
    """The report of a whole play: the keeper brought both record streams back and every starter is at work."""
    starters = {"exits": [], "exits_before_the_cut": [], "at_work_after_s": dict(AT_WORK), "not_at_work": {}}
    return whole() | {"starters": starters | changed}


def test_a_whole_play_counts_its_seconds_to_the_last_starter_at_work() -> None:
    assert gate.misses(with_starters()) == []
    assert gate.back_after_s(with_starters()) == 47.5
    assert gate.line(1, with_starters(), [])["starters"] == AT_WORK


def test_a_starter_that_ended_while_the_records_were_away_is_a_miss() -> None:
    ended = {"starter": "endpoint", "after_s": 6.2, "code": 1, "said": "hive serve refused: the store is gone"}

    [miss] = gate.misses(with_starters(exits=[ended]))

    assert miss.startswith("the endpoint ended with 1 6.2 s after the servers started")
    assert miss.endswith("hive serve refused: the store is gone")


def test_a_starter_that_is_not_at_work_behind_the_open_gate_is_a_miss() -> None:
    waiting = {"worker": "hive join: waiting for as long as it takes"}

    assert gate.misses(with_starters(not_at_work=waiting)) == [
        "the worker is not at work behind the open gate: hive join: waiting for as long as it takes"
    ]


def test_a_whole_play_slower_than_the_aim_is_a_miss() -> None:
    slow = with_starters(at_work_after_s={"hub": 700.0})

    assert gate.misses(slow) == ["the gate opened 700.5 s after the servers started, the aim is 600 s"]


def test_the_gate_told_to_play_whole_plays_the_scene_with_the_starters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenes = list[power.Scene]()

    def played(folder: Path, scene: power.Scene, within_s: float, binary: str | None = None) -> dict[str, Any]:
        scenes.append(scene)
        return with_starters()

    monkeypatch.setattr(gate, "played", played)

    assert gate.main(["--plays", "2", "--report", str(tmp_path / "report.json"), "--whole"]) == 0
    assert scenes == [power.SCENES["night-whole"]] * 2
    assert power.SCENES["night-whole"].starters and power.SCENES["night-whole"].keeper
    assert power.SCENES["night-whole"].keeper_after_s > float(starters.GRACE_S)
