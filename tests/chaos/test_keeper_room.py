"""What a repair needs of the keeper's memory, measured on real servers for two sizes of a stream of one record a
key: the keeper's own lists and the one lone server it runs at a time. The slope is the need of every further key.
The base the measure finds leaves out what the keeper's own process holds before a repair and moves by some MiB from
run to run, so the keeper's base may stand up to sixteen times above it.

The repair runs in a process of its own and its need is the growth of the most that process held. Tracing every
allocation found the same at 40 thousand keys, the larger size until 28 December 2026: 31 MiB against 30 to 35, in 28
to 33 seconds against 5 to 6.

The sizes lie far enough apart that one run of each holds the slope. Over 90 pairings of runs on that day the former
larger size gave 1339 to 1776 bytes a key against the 1800 the keeper counts, and 1474 to 1904 a record of a stream
with a history against 2400; the 80 thousand used now gave 1255 to 1417 a key and 1411 to 1650 a record. The time
grows with the keys and the copies and little with what the stream lacks, an eighth here with two copies, which
changes neither the lists the keeper holds nor how many lone servers run at once."""

import asyncio
import multiprocessing
import subprocess
from collections.abc import Mapping
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import nats
import pytest

from scripts.stream_keeper import alone, mend, service, watch
from scripts.stream_keeper.service import Keeper
from tests.events.nats_server import binary, running
from tests.stream_keeper.test_service import settings

STREAM = "KV_kept"
KEPT = watch.Stream(STREAM, "$G", 3, ())
CONFIG = {"name": STREAM, "subjects": ["$KV.kept.>"], "max_msgs_per_subject": 1, "storage": "file"}
SIZES = (5_000, 80_000)
COPIES, LACKS = 2, 8
AT_ONCE = 500


def key(number: int) -> str:
    return f"$KV.kept.tasks.t-{number:09d}.claim-and-state-of-a-task"


async def fill(url: str, keys: int, config: dict[str, Any] = CONFIG) -> None:
    """Make the stream and write the first `keys` keys, each at the sequence of its number."""
    client = await nats.connect(url)
    try:
        js = client.jetstream()
        await js.add_stream(config=None, **config)
        for start in range(0, keys, AT_ONCE):
            await asyncio.gather(
                *(js.publish(key(number), b"x" * 200) for number in range(start, min(keys, start + AT_ONCE)))
            )
    finally:
        await client.close()


def memory(process: int | str, what: str) -> int:
    """What the system says the process holds, in bytes: `VmRSS` is what it holds now, `VmHWM` the most it has held."""
    for line in Path(f"/proc/{process}/status").read_text().splitlines():
        if line.startswith(f"{what}:"):
            return int(line.split()[1]) * 1024
    return 0


async def repaired(keeper: Keeper, url: str, copies: dict[str, Path], keys: int, kept: watch.Stream) -> int:
    """Read the copies and write back the eighth the live stream lacks, as a repair does; how many records it wrote. A
    stream with a history is written back from its newest copy, with the newest record of every subject still held as
    in a repair."""
    live, floor = await nats.connect(url), mend.Floor(keys - keys // LACKS)
    try:
        wanted, _ = await keeper.read(kept, copies, service.Outcome(kept.name, "measured"))
        if kept.history:
            async with keeper.reading(kept, copies["nats-0"]) as reader:
                mended = await keeper.written_back_history(live, reader, kept.name, floor, True)
            return mended.written if len(wanted) == keys else -1
        return len((await keeper.written_back(live, kept, copies, wanted, floor)).written)
    finally:
        await live.close()


def apart(
    kind: type[Keeper], held: service.Settings, url: str, copies: dict[str, Path], keys: int, kept: watch.Stream
) -> dict[str, int]:
    """One repair in the process this runs in, which does nothing else: what the process grew by at most, the most a
    lone server held, how many of them ran at once and how many records were written."""
    keeper, lone, peaks, at_once, start = kind(held), list[subprocess.Popen[bytes]](), [0], [0], subprocess.Popen
    with pytest.MonkeyPatch.context() as patch:

        def started(*command: Any, **options: Any) -> subprocess.Popen[bytes]:
            process = start(*command, **options)
            lone.append(process)
            at_once[0] = max(at_once[0], sum(1 for one in lone if one.poll() is None))
            end = process.terminate

            def ended() -> None:
                peaks.append(memory(process.pid, "VmHWM"))
                end()

            patch.setattr(process, "terminate", ended)
            return process

        patch.setattr(subprocess, "Popen", started)
        before = memory("self", "VmRSS")
        Path("/proc/self/clear_refs").write_text("5")
        written = asyncio.run(repaired(keeper, url, copies, keys, kept))
        grown = memory("self", "VmHWM") - before
    return {"keys": keys, "python": grown, "lone": max(peaks), "at_once": at_once[0], "written": written}


def measured(tmp_path: Path, keys: int, kept: watch.Stream = KEPT, kind: type[Keeper] = Keeper) -> dict[str, int]:
    store, config = tmp_path / f"store-{keys}", CONFIG | ({"max_msgs_per_subject": 64} if kept.history else {})
    with running(store, on_disk=True) as url:
        asyncio.run(fill(url, keys, config))
    copies = {
        f"nats-{number}": alone.secure(store, tmp_path / f"copy-{keys}-{number}", "$G", STREAM)
        for number in range(COPIES)
    }
    held = replace(settings(tmp_path), binary=binary(), mends_history=kept.history)
    with running(tmp_path / f"live-{keys}", on_disk=True) as url:
        asyncio.run(fill(url, keys - keys // LACKS, config))
        with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as own:
            return own.submit(apart, kind, held, url, copies, keys, kept).result()


def slope(small: dict[str, int], large: dict[str, int]) -> tuple[float, float, str]:
    """The bytes every further key needs, the bytes a repair needs with no key at all, and both in words."""
    needs = [one["python"] + one["lone"] for one in (small, large)]
    per_key = (needs[1] - needs[0]) / (large["keys"] - small["keys"])
    base = needs[0] - per_key * small["keys"]
    return per_key, base, f"{per_key:.0f} bytes a key above {base / (1 << 20):.0f} MiB, from {small} and {large}"


@pytest.mark.timeout(240)
@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_a_repair_needs_no_more_memory_for_every_key_than_the_keeper_counts_and_runs_one_lone_server_at_a_time(
    tmp_path: Path,
) -> None:
    small, large = (measured(tmp_path, keys) for keys in SIZES)
    per_key, base, said = slope(small, large)

    assert (small["at_once"], large["at_once"]) == (1, 1), said
    assert (small["written"], large["written"]) == (small["keys"] // LACKS, large["keys"] // LACKS), said
    assert per_key <= service.ROOM_PER_KEY, said
    assert base <= service.ROOM_BASE, said
    assert per_key >= service.ROOM_PER_KEY / 2, said
    assert base >= service.ROOM_BASE / 16, said


@pytest.mark.timeout(240)
@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_a_repair_of_a_stream_with_a_history_needs_no_more_memory_for_every_record_than_the_keeper_counts(
    tmp_path: Path,
) -> None:
    """Every record is the only one of its key: the most a record of a stream with a history can need."""
    small, large = (measured(tmp_path, records, replace(KEPT, history=True)) for records in SIZES)
    per_record, base, said = slope(small, large)

    assert (small["at_once"], large["at_once"]) == (1, 1), said
    assert (small["written"], large["written"]) == (small["keys"] // LACKS, large["keys"] // LACKS), said
    assert per_record <= service.ROOM_PER_RECORD, said
    assert base <= service.ROOM_BASE, said
    assert per_record >= service.ROOM_PER_RECORD / 2, said
    assert base >= service.ROOM_BASE / 16, said


class Heavier(Keeper):
    """A keeper that holds, beside its lists, as many bytes for every key as the keeper counts for the whole repair."""

    async def read(
        self, stream: watch.Stream, copies: Mapping[str, Path], outcome: service.Outcome
    ) -> tuple[dict[str, tuple[int, str]], mend.Record | None]:
        wanted, gate = await super().read(stream, copies, outcome)
        self.more = [b"x" * service.ROOM_PER_KEY for _ in wanted]
        return wanted, gate


@pytest.mark.timeout(240)
@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_the_measure_sees_a_keeper_that_holds_more_for_every_key_than_it_counts(tmp_path: Path) -> None:
    """Beside a keeper as it is, so what the measure finds more is what the heavier one holds beside its lists. Half
    of it is asked for, since a process gives new objects some of the room it holds already."""
    found, keys = dict[str, int](), SIZES[0]
    for kind in (Keeper, Heavier):
        (tmp_path / kind.__name__).mkdir()
        found[kind.__name__] = measured(tmp_path / kind.__name__, keys, kind=kind)["python"]

    assert found["Heavier"] - found["Keeper"] > service.ROOM_PER_KEY * keys / 2, found
