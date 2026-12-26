"""Not for dev, it waits five minutes: a removed server joins again on its old disk and nothing that was written is lost."""

import asyncio
import time

import pytest

from scripts.hive import server_removal
from tests.hive.test_account_push_nats import Cluster
from tests.hive.test_server_removal_nats import (
    GONE,
    STAY,
    STREAMS,
    again,
    client,
    four,  # noqa: F401
    removal,
    until_said,
    write,
)


async def returns(four: Cluster) -> None:  # noqa: F811
    writer = await client(four)
    js = writer.jetstream(timeout=5)
    for name in STREAMS:
        await again(lambda: js.add_stream(name=name, subjects=[f"{name}.>"], num_replicas=3))
    stop, acked = asyncio.Event(), {name: dict[int, str]() for name in STREAMS}
    writers = [asyncio.create_task(write(js, name, acked[name], stop)) for name in STREAMS]
    try:
        for name in STREAMS:
            info = await again(lambda: js.stream_info(name))
            if GONE in {info.cluster.leader, *(one.name for one in info.cluster.replicas or [])}:
                await again(lambda: js.delete_stream(name))
                acked[name].clear()
        four.stop(GONE)
        for name in STREAMS:
            await again(lambda: js.add_stream(name=name, subjects=[f"{name}.>"], num_replicas=3))
        await until_said(four, "nothing speaks against it")
        for _ in range(20):
            if f"removed {GONE}" in (said := await removal(four, GONE)):
                break
            await asyncio.sleep(0.2)
        assert "the group of 3, 2 must agree:" in said
        removed = time.monotonic()
        await asyncio.sleep(330)
        four.start(GONE)
        said = await until_said(four, f"{GONE}: current")
        print(f"back {time.monotonic() - removed:.0f} s after the removal:\n{said}")
        assert "the group of 4, 3 must agree:" in said
        four.stop(STAY[1])
        await asyncio.sleep(3)
        count = {name: len(acked[name]) for name in STREAMS}
        await asyncio.sleep(6)
        assert all(len(acked[name]) > count[name] for name in STREAMS)
        four.start(STAY[1])
    finally:
        stop.set()
        await asyncio.gather(*writers)
    for name in STREAMS:
        for seq, text in acked[name].items():
            assert (await again(lambda: js.get_msg(name, seq))).data.decode() == text
        print(f"{name}: {len(acked[name])} writes read back")
    await writer.close()


@pytest.mark.timeout(900)
def test_a_removed_server_joins_again_after_five_minutes(
    four: Cluster,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server_removal, "HELD_S", 5.0)
    asyncio.run(returns(four))
