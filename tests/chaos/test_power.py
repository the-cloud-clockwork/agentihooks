import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.chaos import power
from tests.events.nats_server import binary

MOST_PLAYS = 3


def met(tmp_path: Path, scene: power.Scene, within_s: float) -> dict[str, Any]:
    """Play the night's cut until it meets the fault: without the keeper every copy of both record streams waits and
    none leads, with the keeper both streams needed it. A play in which a stream stood by itself did not meet the
    fault, must end whole when the keeper watched, and is played again."""
    for number in range(MOST_PLAYS):
        report = asyncio.run(power.play(tmp_path / str(number), scene, within_s=within_s, binary=binary()))
        waiting = [name for name, one in report["servers"].items() if one["log"].get("catchup aborted, no leader")]
        ways = [one["way"] for one in report["streams"].values()]
        if scene.keeper and all(way.startswith("by the keeper") for way in ways):
            return report | {"plays": number + 1}
        if not scene.keeper and waiting == list(power.SERVERS[:3]) and set(ways) == {"not back"}:
            return report | {"plays": number + 1}
        assert report["back"] or not scene.keeper, power.told(report)
    pytest.fail(f"the cut did not meet the fault in {MOST_PLAYS} plays")


@pytest.mark.timeout(400)
def test_the_power_cut_of_26_december_leaves_both_record_streams_without_a_leader(tmp_path: Path) -> None:
    report = met(tmp_path, power.NIGHT, 12)

    assert not report["back"], power.told(report)
    assert {name: one["leader"] for name, one in report["streams"].items()} == {
        "KV_swarm-records": "",
        "KV_swarm-login-records": "",
    }, power.told(report)
    assert report["servers"][power.SERVERS[3]]["log"] == {}


@pytest.mark.timeout(500)
def test_the_stream_keeper_brings_both_record_streams_back_after_that_cut_and_opens_the_gate_last(
    tmp_path: Path,
) -> None:
    report = met(tmp_path, power.SCENES["night-keeper"], 120)

    assert report["back"], power.told(report)
    assert report["gate"] == "records"
    steps = [(line["stream"], line["step"]) for line in report["keeper"]]
    assert steps[-1] == ("KV_swarm-records", "opened"), power.told(report)
    assert [step for _, step in steps].count("mended") == 2 and ("KV_swarm-records", "secured") in steps
    assert steps.index(("KV_swarm-records", "secured")) < steps.index(("KV_swarm-records", "led"))
    assert all(one["lost"] == [] and one["revived"] == [] and one["takes"] for one in report["streams"].values())
    assert all(one["unheld"] == [] for one in report["streams"].values()), power.told(report)


def test_a_play_that_ends_early_still_writes_its_report_and_keeps_it_as_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(power.EVIDENCE, str(tmp_path / "evidence"))

    with pytest.raises(RuntimeError, match="exited with"):
        asyncio.run(power.play(tmp_path / "early", power.NIGHT, within_s=1, binary="/bin/false"))

    kept = tmp_path / "evidence" / "power" / f"{tmp_path.name}-early"
    report = json.loads((kept / "report.json").read_text())
    assert (report["back"], report["stages"]) == (False, {}) and "exited with" in report["ended_by"]
    assert set(report["servers"]) == set(power.SERVERS) and report["keeper"] == []
    assert (kept / power.SERVERS[0] / "server.log").is_file()


@pytest.mark.timeout(400)
@pytest.mark.parametrize("scene", ["kept", "fast"])
def test_with_synced_writes_both_record_streams_are_back_by_themselves_or_by_the_keeper(
    tmp_path: Path, scene: str
) -> None:
    played = replace(power.SCENES[scene], keeper=True, loss_s=None)

    report = asyncio.run(power.play(tmp_path / scene, played, within_s=120, binary=binary()))

    assert report["back"], power.told(report)
    assert report["gate"].split()[:1] == ["records"], power.told(report)
