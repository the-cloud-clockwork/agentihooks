import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.chaos import gate, power

pytestmark = pytest.mark.unit

STREAMS = ("KV_swarm-records", "KV_swarm-login-records")
Report = dict[str, Any]


def whole(way: str = "by the keeper, made anew", after_s: float = 30.0) -> Report:
    """The report of a play in which the keeper brought both record streams back."""
    streams = {
        name: {"leader": power.SERVERS[1], "way": way, "led_after_s": 20.0, "after_s": after_s, "takes": True}
        | {kind: [] for kind in ("lost", "unheld", "revived")}
        for name in STREAMS
    }
    steps = ("seen", "secured", "read", "begun", "led", "mended")
    keeper = [{"stream": name, "step": step} for name in STREAMS for step in steps]
    return {
        "back": True,
        "gate": "records",
        "streams": streams,
        "keeper": [*keeper, {"stream": STREAMS[0], "step": "opened"}],
        "stages": {"cut": 10.0, "started again": 10.5},
        "cuts": 1,
    }


def changed(change: Callable[[Report], object]) -> Report:
    report = whole()
    change(report)
    return report


@pytest.mark.feature("power-cut-gate")
def test_a_play_in_which_the_keeper_brought_both_streams_back_whole_has_no_miss() -> None:
    assert gate.misses(whole()) == []
    assert gate.met(whole())
    assert gate.back_after_s(whole()) == 30.5


FALLS_SHORT: list[tuple[Callable[[Report], object], str]] = [
    (lambda report: report.update(back=False), "the record streams are not back with the gate open"),
    (lambda report: report.update(gate="held by the stream keeper"), "the gate says 'held by the stream keeper'"),
    (lambda report: report["keeper"].pop(), "the keeper did not open the gate as its last step"),
    (
        lambda report: report["streams"][STREAMS[1]].update(way="by itself"),
        "KV_swarm-login-records came back by itself: the cut did not meet the fault",
    ),
    (
        lambda report: report["streams"][STREAMS[0]].update(lost=["cold.1: NotFoundError", "cold.2: NotFoundError"]),
        "KV_swarm-records: 2 acknowledged records lost, the first cold.1: NotFoundError",
    ),
    (
        lambda report: report["streams"][STREAMS[0]].update(unheld=["warm.7: NotFoundError"]),
        "KV_swarm-records: 1 warm keys without the record that reached a disk, the first warm.7: NotFoundError",
    ),
    (
        lambda report: report["streams"][STREAMS[0]].update(revived=["gone.3"]),
        "KV_swarm-records: 1 deleted keys back, the first gone.3",
    ),
    (lambda report: report["streams"][STREAMS[1]].update(takes=False), "KV_swarm-login-records takes no new record"),
    (
        lambda report: report["keeper"].insert(0, report["keeper"].pop(4)),
        "KV_swarm-records was not secured, then led, then mended",
    ),
    (
        lambda report: report["keeper"].pop(5),
        "KV_swarm-records was not secured, then led, then mended",
    ),
    (
        lambda report: report["streams"][STREAMS[1]].update(after_s=600.0),
        "the gate opened 600.5 s after the servers started, the aim is 600 s",
    ),
]


@pytest.mark.feature("power-cut-gate")
@pytest.mark.parametrize(("change", "said"), FALLS_SHORT)
def test_every_way_a_play_falls_short_of_the_way_back_is_named(change: Callable[[Report], object], said: str) -> None:
    assert gate.misses(changed(change)) == [said]


def plays(monkeypatch: pytest.MonkeyPatch, reports: list[Report]) -> list[Path]:
    """Let the gate play the given reports in turn; the folders it played in."""
    folders, left = list[Path](), iter(reports)

    async def play(folder: Path, scene: power.Scene, within_s: float, binary: str | None = None) -> Report:
        assert (scene, within_s) == (power.SCENES["night-keeper"], 120.0)
        folders.append(folder)
        return next(left)

    monkeypatch.setattr(power, "play", play)
    return folders


@pytest.mark.feature("power-cut-gate")
def test_the_gate_plays_the_cuts_in_a_row_names_the_slowest_and_passes_when_none_falls_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders = plays(monkeypatch, [whole(), whole(after_s=41.0), whole()])

    assert gate.main(["--plays", "3", "--report", str(tmp_path / "report.json")]) == 0

    said = json.loads((tmp_path / "report.json").read_text())
    assert [one["play"] for one in said["plays"]] == [1, 2, 3] and said["misses"] == []
    assert (said["slowest"]["play"], said["slowest"]["back_after_s"], said["aim_s"]) == (2, 41.5, 600.0)
    assert len({folder.parent for folder in folders}) == 3


@pytest.mark.feature("power-cut-gate")
def test_the_gate_fails_when_one_play_of_the_row_falls_short_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plays(monkeypatch, [whole(), changed(lambda report: report["streams"][STREAMS[0]].update(revived=["gone.3"]))])

    assert gate.main(["--plays", "2", "--report", str(tmp_path / "report.json")]) == 1

    said = json.loads((tmp_path / "report.json").read_text())
    assert said["misses"] == ["play 2: KV_swarm-records: 1 deleted keys back, the first gone.3"]
    assert said["plays"][0]["misses"] == []


@pytest.mark.feature("power-cut-gate")
def test_a_cut_that_did_not_meet_the_fault_is_played_again_and_one_that_is_not_back_ends_the_play(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plays(monkeypatch, [whole(way="by itself"), whole()])
    assert gate.played(tmp_path / "again", power.SCENES["night-keeper"], 120.0)["cuts"] == 2

    plays(monkeypatch, [changed(lambda report: report.update(back=False)), whole()])
    assert gate.played(tmp_path / "ended", power.SCENES["night-keeper"], 120.0)["cuts"] == 1

    never = plays(monkeypatch, [whole(way="by itself")] * 4)
    report = gate.played(tmp_path / "never", power.SCENES["night-keeper"], 120.0)
    assert (len(never), report["cuts"]) == (gate.MOST_CUTS, 3)
    assert gate.misses(report) == [f"{name} came back by itself: the cut did not meet the fault" for name in STREAMS]
