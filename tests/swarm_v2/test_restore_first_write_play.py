"""Throwaway play of task t3270: where a write that follows the create of a stream at once is refused."""

import asyncio
import time
from collections import Counter
from pathlib import Path

import nats
import pytest
from nats.js.errors import NoStreamResponseError, NotFoundError

from hooks.memory import archive
from tests.events import nats_server
from tests.swarm_v2 import test_restored_store_copies as copies

pytestmark = pytest.mark.unit
store = copies.store
copy = copies.copy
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
                await js.publish(f"late.{name}.one", b"x", timeout=2)
                break
            except TimeoutError:
                seen[f"timed out {side} after {tries} refusals"] += 1
                if seen[f"timed out {side} after {tries} refusals"] > 2:
                    return seen, [*refused[:10], f"round {number}: write to {name} led by {leader} stays silent"]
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
        while True:
            try:
                await js.delete_stream(name)
                break
            except NotFoundError:
                break
            except TimeoutError:
                seen["delete timed out"] += 1
                if seen["delete timed out"] > 2:
                    return seen, [*refused[:10], f"round {number}: delete of {name} led by {leader} stays silent"]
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


@pytest.mark.timeout(180)
@pytest.mark.parametrize("size", [2, 3])
@pytest.mark.parametrize("attempt", range(20))
def test_restore_again(
    copy: str, store: archive.ObjectStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: int, attempt: int
) -> None:
    copies.test_a_restore_is_whole_when_the_server_it_talks_to_hears_late_of_the_new_streams(
        copy, store, tmp_path, monkeypatch, size
    )


@pytest.mark.timeout(180)
@pytest.mark.parametrize("attempt", range(20))
def test_the_gate_test_again(
    copy: str,
    store: archive.ObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    attempt: int,
) -> None:
    copies.test_a_listed_store_is_restored_with_one_copy_and_a_line_into_a_cluster_of_two_servers(
        copy, store, tmp_path, monkeypatch, capsys
    )
