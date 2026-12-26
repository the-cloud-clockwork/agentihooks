"""Times the copy of the two big streams at parts of their live shape; lives on a branch that never lands."""

import asyncio
import os
import random
import resource
import signal
import time
from collections.abc import Callable
from pathlib import Path
from types import FrameType

import nats
import pytest

from hooks.memory import archive
from scripts.swarm_v2 import backup_jetstream
from tests.events import nats_server

pytestmark = pytest.mark.unit
LIMIT_S = 100


async def _seed(url: str, part: int, tell: Callable[[str], None]) -> None:
    client = await nats.connect(url)
    js = client.jetstream()
    pick = random.Random(7)
    await js.add_stream(name="AGENTIHOOKS-INBOX", subjects=["inbox.>"], max_msgs_per_subject=64)
    await js.create_key_value(bucket="hub-github", history=64)
    sent = []

    async def put(subject: str, data: bytes) -> None:
        sent.append(await js.publish_async(subject, data))
        if len(sent) == 1000:
            await asyncio.gather(*sent)
            sent.clear()

    for index in range(461_000 // part):
        await put(f"inbox.delivery.{index // 2:064}", pick.randbytes(230).hex().encode())
    tell("seeded the inbox")
    names = max(1, 4700 // part)
    for index in range(350_000 // part):
        name = pick.randrange(names) if index % 3 else index % 40 % names
        await put(f"$KV.hub-github.pull.{name:064}", pick.randbytes(620).hex().encode())
    await asyncio.gather(*sent)
    await client.close()


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize(("part", "place"), [(10, 0), (3, 1)])
def test_timing(tmp_path: Path, part: int, place: int) -> None:
    told: list[str] = []
    began = time.monotonic()

    def tell(step: str) -> None:
        used = resource.getrusage(resource.RUSAGE_SELF)
        cpu = used.ru_utime + used.ru_stime
        told.append(
            f"TIMED 1/{part} {time.monotonic() - began:6.1f}s cpu {cpu:6.1f}s rss {used.ru_maxrss >> 10}M {step}"
        )

    def late(_number: int, frame: FrameType | None) -> None:
        tell(f"stopped in {frame.f_code.co_qualname if frame else None}")
        for task in asyncio.all_tasks():
            for held in task.get_stack():
                told.append(f"TIMED waits {held.f_code.co_filename}:{held.f_lineno} {held.f_code.co_qualname}")
        raise AssertionError("\n".join(told))

    signal.signal(signal.SIGALRM, late)
    signal.alarm(LIMIT_S)
    try:
        with nats_server.running(tmp_path / "source", on_disk=True) as url:
            asyncio.run(_seed(url, part, tell))
            tell("seeded")
            processors = sorted(os.sched_getaffinity(0))
            tell(f"seeded, {len(processors)} processors")
            os.sched_setaffinity(0, {processors[place % len(processors)]})
            with nats_server.running(tmp_path / "target", on_disk=True) as target:
                store = archive.ObjectStore(tmp_path / "archive")
                names = ["AGENTIHOOKS-INBOX", "KV_hub-github"]
                set_id = backup_jetstream.capture(backup_jetstream.Server(url), store, 1.0, names, tell)
                report = backup_jetstream.drill(store, set_id, backup_jetstream.Server(target), tell=tell)
                tell(f"done {report['status']} {report.get('lost')} {report.get('error')}")
    finally:
        signal.alarm(0)
    pytest.fail("\n".join(told))
