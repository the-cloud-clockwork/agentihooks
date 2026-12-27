import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from tests.chaos import power
from tests.events.nats_server import binary


def test_the_power_cut_of_26_december_leaves_both_record_streams_without_a_leader(tmp_path: Path) -> None:
    report = asyncio.run(power.play(tmp_path / "night", power.NIGHT, within_s=12, binary=binary()))

    assert not report["back"], power.told(report)
    assert {name: one["leader"] for name, one in report["streams"].items()} == {
        "KV_swarm-records": "",
        "KV_swarm-login-records": "",
    }, power.told(report)
    waiting = [name for name, one in report["servers"].items() if one["log"].get("catchup aborted, no leader")]
    assert waiting == list(power.SERVERS[:3]), power.told(report)
    assert report["servers"][power.SERVERS[3]]["log"] == {}


@pytest.mark.timeout(180)
def test_the_stream_keeper_brings_both_record_streams_back_after_that_cut_and_opens_the_gate_last(
    tmp_path: Path,
) -> None:
    report = asyncio.run(power.play(tmp_path / "night", power.SCENES["night-keeper"], within_s=90, binary=binary()))

    assert report["back"], power.told(report)
    assert report["gate"] == "records"
    steps = [(line["stream"], line["step"]) for line in report["keeper"]]
    assert steps[-1] == ("KV_swarm-records", "opened"), power.told(report)
    assert [step for _, step in steps].count("mended") == 2 and ("KV_swarm-records", "secured") in steps
    assert steps.index(("KV_swarm-records", "secured")) < steps.index(("KV_swarm-records", "led"))
    assert all(one["lost"] == [] and one["revived"] == [] for one in report["streams"].values())
    assert all(one["way"].startswith("by the keeper") for one in report["streams"].values()), power.told(report)


@pytest.mark.timeout(240)
@pytest.mark.parametrize("scene", ["kept", "fast"])
def test_with_synced_writes_both_record_streams_are_back_by_themselves_or_by_the_keeper(
    tmp_path: Path, scene: str
) -> None:
    played = replace(power.SCENES[scene], keeper=True, loss_s=None)

    report = asyncio.run(power.play(tmp_path / scene, played, within_s=120, binary=binary()))

    assert report["back"], power.told(report)
    assert report["gate"].split()[:1] == ["records"], power.told(report)
