"""Measures the copy of the big streams at a part of their live shape; lives on a branch that never lands."""

import asyncio
import os
import random
import resource
import time
from pathlib import Path

import nats
import pytest

from hooks.memory import archive
from scripts.swarm_v2 import backup_jetstream
from tests.events import nats_server

pytestmark = pytest.mark.unit
PART = 5


async def _seed(url: str) -> None:
    client = await nats.connect(url)
    js = client.jetstream()
    pick = random.Random(7)
    await js.add_stream(name="AGENTIHOOKS-BIG", subjects=["swarm.>"], duplicate_window=120.0)
    await js.create_key_value(bucket="hub-versions", history=64)
    await js.create_key_value(bucket="hub-github", history=64)
    sent = []

    async def put(subject: str, data: bytes, headers: dict[str, str] | None = None) -> None:
        sent.append(await js.publish_async(subject, data, headers=headers))
        if len(sent) == 3000:
            await asyncio.gather(*sent)
            sent.clear()

    for index in range(461_000 // PART):
        await put(
            f"swarm.rig.events.task.{index % 97}", pick.randbytes(210).hex().encode(), {"Nats-Msg-Id": f"{index:064}"}
        )
    names = 831_000 // PART
    for index in range(2_011_000 // PART):
        name = index if index < names else pick.randrange(names) if index % 3 else 5
        headers = {"Nats-Expected-Last-Subject-Sequence": "0"} if index < names else None
        await put(f"$KV.hub-versions.pulls.task.{name:064}", b"17", headers)
    for index in range(350_000 // PART):
        name = index if index < 4700 // PART else pick.randrange(4700 // PART)
        await put(f"$KV.hub-github.pull.{name:064}", pick.randbytes(620).hex().encode())
    await asyncio.gather(*sent)
    await client.close()


@pytest.mark.feature("bus-backup-off-workstation")
def test_measure(tmp_path: Path) -> None:
    told: list[str] = []
    began = time.monotonic()

    def tell(step: str) -> None:
        used = resource.getrusage(resource.RUSAGE_SELF)
        cpu = used.ru_utime + used.ru_stime
        told.append(f"{time.monotonic() - began:7.1f}s cpu {cpu:6.1f}s rss {used.ru_maxrss >> 10}M {step}")

    with nats_server.running(tmp_path / "source") as url:
        asyncio.run(_seed(url))
        tell("seeded")
        os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
        with nats_server.running(tmp_path / "target") as target:
            store = archive.ObjectStore(tmp_path / "archive")
            names = ["AGENTIHOOKS-BIG", "KV_hub-versions", "KV_hub-github"]
            set_id = backup_jetstream.capture(backup_jetstream.Server(url), store, 1.0, names, tell)
            report = backup_jetstream.drill(store, set_id, backup_jetstream.Server(target), tell=tell)
            tell(f"done {report['status']} {report.get('lost')} {report.get('error')}")
    pytest.fail("\n".join(told))
