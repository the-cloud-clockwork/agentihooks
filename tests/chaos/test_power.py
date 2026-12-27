import asyncio
from pathlib import Path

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
