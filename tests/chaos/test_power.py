import asyncio
from pathlib import Path

from tests.chaos import power
from tests.events.nats_server import binary


def test_every_record_stream_leads_again_and_holds_its_records_after_the_power_cut_of_26_december(
    tmp_path: Path,
) -> None:
    report = asyncio.run(power.play(tmp_path / "night", power.NIGHT, within_s=15, binary=binary()))

    assert report["back"], power.told(report)
