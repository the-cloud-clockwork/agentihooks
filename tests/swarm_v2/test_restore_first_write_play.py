"""Throwaway play of task t3270: where a write that follows the create of a stream at once is refused."""

import asyncio
import time
from collections import Counter
from pathlib import Path

import nats
import pytest
from nats.js.errors import NoStreamResponseError

from tests.events import nats_server

pytestmark = pytest.mark.unit
ROUNDS_S = 25.0


async def _played(url: str, again: bool, most: int) -> tuple[Counter[str], list[str]]:
    client = await nats.connect(url)
    js = client.jetstream()
    here = client.connected_server_version and client._server_info["server_name"]
    seen: Counter[str] = Counter()
    refused: list[str] = []
    stop = time.monotonic() + ROUNDS_S
    number = 0
    while time.monotonic() < stop and number < most:
        number += 1
        name = "PLAY" if again else f"PLAY{number}"
        created = await js.add_stream(name=name, subjects=[f"late.{name}.>"], num_replicas=1)
        assert created.cluster
        leader = created.cluster.leader
        side = "none" if not leader else "connected" if leader == here else "other"
        seen[f"created {side}"] += 1
        started = time.monotonic()
        tries = 0
        while True:
            try:
                await js.publish(f"late.{name}.one", b"x")
                break
            except NoStreamResponseError:
                tries += 1
                await asyncio.sleep(0)
        if tries:
            seen[f"refused {side}"] += 1
            info = await js.stream_info(name)
            refused.append(
                f"{name} leader {leader} client on {here}: {tries} refusals in "
                f"{(time.monotonic() - started) * 1000:.2f} ms, last_seq {info.state.last_seq}"
            )
        await js.delete_stream(name)
    await client.close()
    return seen, refused


@pytest.mark.timeout(180)
@pytest.mark.parametrize("again", [False, True], ids=["new-names", "deleted-and-created"])
def test_natural(tmp_path: Path, again: bool) -> None:
    with nats_server.cluster(tmp_path / "cluster", 2) as servers:
        seen, refused = asyncio.run(_played(servers[0], again, 20000))
    pytest.fail(f"{dict(seen)}\n" + "\n".join(refused[:15]))


@pytest.mark.timeout(180)
@pytest.mark.parametrize("again", [False, True], ids=["new-names", "deleted-and-created"])
def test_interest_held_back(tmp_path: Path, again: bool) -> None:
    with nats_server.cluster(tmp_path / "cluster", 2, late="late.") as servers:
        seen, refused = asyncio.run(_played(servers[0], again, 12))
    pytest.fail(f"{dict(seen)}\n" + "\n".join(refused[:15]))
