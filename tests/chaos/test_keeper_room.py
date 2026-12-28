"""What a repair needs of the keeper's memory, measured on real servers for two sizes of a stream of one record a
key: the keeper's own lists and the one lone server it runs at a time. The slope is the need of every further key.
The base the measure finds leaves out what the keeper's own process holds before a repair, which the trace does not
see, and moves by some MiB from run to run, so the keeper's base may stand up to sixteen times above it.

The sizes are the smallest that show the slope: measured three times each on 28 December 2026, a larger size of 20
thousand keys gave 1004 to 2687 bytes a key and one of 40 thousand 1334 to 1601, against the 900 to 1800 the tests
hold. The time grows with the keys the stream lacks and with the copies, so the stream lacks an eighth and has two
copies, which changes neither the lists the keeper holds nor how many lone servers run at once."""

import asyncio
import gc
import json
import multiprocessing
import subprocess
import time
import tracemalloc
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
SIZES = (5_000, 40_000)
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


def most_resident(pid: int) -> int:
    """The most memory the process has held, in bytes."""
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1]) * 1024
    return 0


async def repaired(keeper: Keeper, url: str, copies: dict[str, Path], keys: int, kept: watch.Stream) -> tuple[int, int]:
    """Read the copies and write back the eighth the live stream lacks, as a repair does; the most memory the
    keeper's own objects took and how many records it wrote. A stream with a history is written back from its newest copy,
    with the newest record of every subject still held as in a repair."""
    live = await nats.connect(url)
    tracemalloc.start()
    try:
        wanted, _ = await keeper.read(kept, copies, service.Outcome(kept.name, "measured"))
        if kept.history:
            async with keeper.reading(kept, copies["nats-0"]) as reader:
                mended = await keeper.written_back_history(
                    live, reader, kept.name, mend.Floor(keys - keys // LACKS), True
                )
            written = mended.written if len(wanted) == keys else -1
        else:
            written = len(
                (await keeper.written_back(live, kept, copies, wanted, mend.Floor(keys - keys // LACKS))).written
            )
        return tracemalloc.get_traced_memory()[1], written
    finally:
        tracemalloc.stop()
        await live.close()


def measured(tmp_path: Path, keys: int, monkeypatch: pytest.MonkeyPatch, kept: watch.Stream = KEPT) -> dict[str, int]:
    store, config = tmp_path / f"store-{keys}", CONFIG | ({"max_msgs_per_subject": 64} if kept.history else {})
    with running(store, on_disk=True) as url:
        asyncio.run(fill(url, keys, config))
    copies = {
        f"nats-{number}": alone.secure(store, tmp_path / f"copy-{keys}-{number}", "$G", STREAM)
        for number in range(COPIES)
    }
    keeper = Keeper(replace(settings(tmp_path), binary=binary(), mends_history=kept.history))
    lone, peaks, at_once, start = list[subprocess.Popen[bytes]](), list[int](), [0], subprocess.Popen

    def started(*command: Any, **options: Any) -> subprocess.Popen[bytes]:
        process = start(*command, **options)
        lone.append(process)
        at_once[0] = max(at_once[0], sum(1 for one in lone if one.poll() is None))
        end = process.terminate

        def ended() -> None:
            peaks.append(most_resident(process.pid))
            end()

        monkeypatch.setattr(process, "terminate", ended)
        return process

    with running(tmp_path / f"live-{keys}", on_disk=True) as url:
        asyncio.run(fill(url, keys - keys // LACKS, config))
        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "Popen", started)
            python, written = asyncio.run(repaired(keeper, url, copies, keys, kept))
    return {"keys": keys, "python": python, "lone": max(peaks), "at_once": at_once[0], "written": written}


def slope(small: dict[str, int], large: dict[str, int]) -> tuple[float, float, str]:
    """The bytes every further key needs, the bytes a repair needs with no key at all, and both in words."""
    needs = [one["python"] + one["lone"] for one in (small, large)]
    per_key = (needs[1] - needs[0]) / (large["keys"] - small["keys"])
    base = needs[0] - per_key * small["keys"]
    return per_key, base, f"{per_key:.0f} bytes a key above {base / (1 << 20):.0f} MiB, from {small} and {large}"


@pytest.mark.timeout(240)
@pytest.mark.feature("keeper-repairs-within-its-memory")
def test_a_repair_needs_no_more_memory_for_every_key_than_the_keeper_counts_and_runs_one_lone_server_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    small, large = (measured(tmp_path, keys, monkeypatch) for keys in SIZES)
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every record is the only one of its key: the most a record of a stream with a history can need."""
    small, large = (measured(tmp_path, records, monkeypatch, replace(KEPT, history=True)) for records in SIZES)
    per_record, base, said = slope(small, large)

    assert (small["at_once"], large["at_once"]) == (1, 1), said
    assert (small["written"], large["written"]) == (small["keys"] // LACKS, large["keys"] // LACKS), said
    assert per_record <= service.ROOM_PER_RECORD, said
    assert base <= service.ROOM_BASE, said
    assert per_record >= service.ROOM_PER_RECORD / 2, said


def resident(name: str) -> int:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(f"{name}:"):
            return int(line.split()[1]) * 1024
    return 0


async def bare(keeper: Keeper, url: str, copies: dict[str, Path], keys: int, kept: watch.Stream) -> int:
    live = await nats.connect(url)
    floor = mend.Floor(keys - keys // LACKS)
    try:
        wanted, _ = await keeper.read(kept, copies, service.Outcome(kept.name, "measured"))
        if kept.history:
            async with keeper.reading(kept, copies["nats-0"]) as reader:
                return (await keeper.written_back_history(live, reader, kept.name, floor, True)).written
        return len((await keeper.written_back(live, kept, copies, wanted, floor)).written)
    finally:
        await live.close()


def timed(how: str, held: service.Settings, url: str, copies: dict[str, Path], keys: int, kept: watch.Stream) -> Any:
    keeper, lone, peaks, start = Keeper(held), list[subprocess.Popen[bytes]](), list[int](), subprocess.Popen

    def started(*command: Any, **options: Any) -> subprocess.Popen[bytes]:
        process = start(*command, **options)
        lone.append(process)
        end = process.terminate

        def ended() -> None:
            peaks.append(most_resident(process.pid))
            end()

        process.terminate = ended
        return process

    subprocess.Popen = started
    try:
        gc.collect()
        before, reset = resident("VmRSS"), True
        try:
            Path("/proc/self/clear_refs").write_text("5")
        except OSError:
            reset = False
        began = time.monotonic()
        if how == "traced":
            python, written = asyncio.run(repaired(keeper, url, copies, keys, kept))
        else:
            written = asyncio.run(bare(keeper, url, copies, keys, kept))
            python = resident("VmHWM") - before
        seconds = round(time.monotonic() - began, 1)
    finally:
        subprocess.Popen = start
    return {"how": how, "keys": keys, "python": python, "lone": max(peaks), "s": seconds, "n": written, "reset": reset}


@pytest.mark.timeout(800)
@pytest.mark.parametrize("history", [False, True])
def test_measure_only_never_lands(tmp_path: Path, history: bool) -> None:
    kept, found = replace(KEPT, history=history), list[Any]()
    for keys in SIZES:
        store, config = tmp_path / f"store-{keys}", CONFIG | ({"max_msgs_per_subject": 64} if history else {})
        with running(store, on_disk=True) as url:
            asyncio.run(fill(url, keys, config))
        held = replace(settings(tmp_path), binary=binary(), mends_history=history)
        for number, how in enumerate(("traced", "plain", "apart", "apart", "apart")):
            copies = {
                f"nats-{one}": alone.secure(store, tmp_path / f"copy-{keys}-{number}-{one}", "$G", STREAM)
                for one in range(COPIES)
            }
            with running(tmp_path / f"live-{keys}-{number}", on_disk=True) as url:
                asyncio.run(fill(url, keys - keys // LACKS, config))
                if how == "apart":
                    began = time.monotonic()
                    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
                        one = pool.submit(timed, how, held, url, copies, keys, kept).result()
                    one["whole"] = round(time.monotonic() - began, 1)
                else:
                    one = timed(how, held, url, copies, keys, kept)
            found.append(one)
    pytest.fail("MEASURED " + json.dumps(found))
