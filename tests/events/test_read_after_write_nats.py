"""Reads a record back right after its write was acknowledged, with one of the three servers of its bucket stopped: the
one that led the bucket, so the others elected a leader first."""

import asyncio
import json
import os
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from nats.errors import Error as NatsError
from nats.errors import TimeoutError as BusTimeout
from nats.js import api

from scripts.events import nats, nats_batch
from scripts.events.config import BusConfig
from tests.events import nats_server

BUCKET, KEY = "readback", "record"
STREAM, SUBJECT = f"KV_{BUCKET}", f"$KV.{BUCKET}.{KEY}"
ROUNDS = 1000
SETTLE_S = 30
DIRECT, LEADER, BATCH, WIDE = PATHS = ("direct get", "leader get", "get_many", "get_many through a consumer")
BESIDE = [f"beside-{number}" for number in range(nats_batch.READERS)]
KEYS = {BATCH: [KEY], WIDE: [*BESIDE, KEY]}
BEHIND, COPIED = "BEHIND", "copied"


def _write(bus: Any, value: int) -> int:
    return bus._loop.run(bus._js.publish(SUBJECT, str(value).encode())).seq


def _write_and_get(bus: Any, value: int, direct: bool) -> tuple[int, int, int]:
    async def both() -> tuple[int, int, int]:
        ack = await bus._js.publish(SUBJECT, str(value).encode())
        found = await bus._js.get_msg(STREAM, subject=SUBJECT, direct=direct)
        return ack.seq, found.seq, int(found.data)

    return bus._loop.run(both())


def _write_and_get_many(bus: Any, value: int, keys: list[str]) -> tuple[int, int, int]:
    written = _write(bus, value)
    entry = bus.state(BUCKET).get_many(keys)[-1]
    if entry is None:
        return written, 0, 0
    return written, entry.revision, int(entry.value)


def _leader(bus: Any) -> str | None:
    return bus._loop.run(bus._js.stream_info(STREAM)).cluster.leader


def _settle(bus: Any, gone: str) -> None:
    """Return once the bucket has a leader other than the stopped server and answers a write and a batch read."""
    stop = time.monotonic() + SETTLE_S
    while True:
        try:
            for keys in KEYS.values():
                _write_and_get_many(bus, 0, keys)
            if _leader(bus) not in (None, gone):
                return
        except (NatsError, asyncio.TimeoutError):
            if time.monotonic() >= stop:
                raise
        assert time.monotonic() < stop, f"{STREAM} has no new leader after {SETTLE_S}s"
        time.sleep(0.2)


def _report(rows: list[dict[str, Any]], counts: dict[str, dict[str, int]], folder: Path) -> None:
    folder = Path(os.environ.get("PROOF_REPORT_DIR", folder))
    folder.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(counts), *(json.dumps(row) for row in rows)]
    (folder / "read-after-write.jsonl").write_text("\n".join(lines) + "\n")


@pytest.mark.timeout(300)
@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("part", range(10))
def test_no_batch_or_leader_read_is_older_than_the_last_write_with_one_of_three_servers_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, part: int
) -> None:
    if folder := os.environ.get("PROOF_REPORT_DIR"):
        monkeypatch.setenv("PROOF_REPORT_DIR", f"{folder}/part-{part}")
    consumers: list[dict[str, Any]] = []
    create = nats_batch._consumer

    async def noted(*args: Any) -> tuple[Any, dict[str, Any]]:
        sub, info = await create(*args)
        consumers.append(info)
        return sub, info

    monkeypatch.setattr(nats_batch, "_consumer", noted)
    rows: list[dict[str, Any]] = []
    with nats_server.cluster(tmp_path / "cluster") as servers:
        buses = {url: nats.open_bus(BusConfig(backend="nats", url=url, replicas=3)) for url in servers}
        try:
            for bus in buses.values():
                bus.state(BUCKET)
            first: Any = buses[servers[0]]
            config = first._loop.run(first._js.stream_info(STREAM)).config
            assert config.num_replicas == 3
            first._loop.run(first._js.update_stream(config=replace(config, allow_direct=True)))
            for key in BESIDE:
                first.state(BUCKET).create(key, b"0")
            gone = _leader(first)
            assert gone is not None
            stopped = servers[int(gone.rpartition("-")[2])]
            buses.pop(stopped).close()
            left: list[Any] = [buses[url] for url in servers.stop(stopped)]
            assert len(left) == 2
            for bus in left:
                _settle(bus, gone)
            for number in range(ROUNDS):
                bus = left[number % len(left)]
                leader = _leader(bus)
                for step, path in enumerate(PATHS, 1):
                    value = number * len(PATHS) + step
                    consumers.clear()
                    if keys := KEYS.get(path):
                        written, seq, read = _write_and_get_many(bus, value, keys)
                    else:
                        written, seq, read = _write_and_get(bus, value, path == DIRECT)
                    server = "not named" if path == DIRECT else leader
                    for info in consumers:
                        server = info["cluster"]["leader"]
                        bus._loop.run(bus._js.delete_consumer(STREAM, info["name"]))
                    rows.append(
                        {
                            "round": number,
                            "path": path,
                            "written": [value, written],
                            "read": [read, seq],
                            "old": seq < written,
                            "asked": bus._nc._server_info["server_name"],
                            "leader": leader,
                            "answered": server,
                        }
                    )
        finally:
            old = Counter(row["path"] for row in rows if row["old"])
            reads = Counter(row["path"] for row in rows)
            counts = {path: {"reads": reads[path], "old": old[path]} for path in PATHS}
            _report(rows, counts, tmp_path)
            for bus in buses.values():
                bus.close()
    assert reads == dict.fromkeys(PATHS, ROUNDS)
    wrong = [row for row in rows if row["old"] and row["path"] != DIRECT]
    assert (old[LEADER], old[BATCH], old[WIDE]) == (0, 0, 0), f"{counts}: {wrong[:10]}"


@contextmanager
def _behind(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, Callable[[int], Any]]]:
    """A bus whose consumers read a second stream, which holds the first write of each key under the same name and
    sequence but not the last write of KEY, as a server behind the leader does; and what stores a value of KEY there."""
    create = nats_batch._consumer

    async def elsewhere(js: Any, stream: str, *rest: Any) -> tuple[Any, dict[str, Any]]:
        sub, info = await create(js, BEHIND, *rest)
        return sub, {**info, "cluster": {"leader": "behind"}}

    with nats_server.running(folder / "one") as url:
        bus: Any = nats.open_bus(BusConfig(backend="nats", url=url))

        def store(subject: str, value: int) -> int:
            return bus._loop.run(bus._js.publish(subject, str(value).encode())).seq

        try:
            bus.state(BUCKET)
            copy = api.StreamConfig(
                name=BEHIND,
                subjects=[f"{COPIED}.>"],
                subject_transform=api.SubjectTransform(src=f"{COPIED}.>", dest=">"),
                max_msgs_per_subject=1,
            )
            bus._loop.run(bus._js.add_stream(copy))
            for key in KEYS[WIDE]:
                subject = f"$KV.{BUCKET}.{key}"
                assert store(subject, 1) == store(f"{COPIED}.{subject}", 1)
            store(SUBJECT, 2)
            monkeypatch.setattr(nats_batch, "_consumer", elsewhere)
            yield bus, lambda value: store(f"{COPIED}.{SUBJECT}", value)
        finally:
            bus.close()


@pytest.mark.feature("bus-state-batch")
def test_a_batch_read_from_a_server_behind_the_leader_waits_for_the_last_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _behind(tmp_path, monkeypatch) as (bus, catch_up), ThreadPoolExecutor(1) as pool:
        read = pool.submit(bus.state(BUCKET).get_many, KEYS[WIDE])
        early = wait([read], timeout=0.5).done
        catch_up(2)
        entries = read.result(10)
    assert [entry and entry.value for entry in entries] == [*[b"1"] * len(BESIDE), b"2"]
    assert not early


@pytest.mark.feature("bus-state-batch")
def test_a_batch_read_from_a_server_that_stays_behind_the_leader_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _behind(tmp_path, monkeypatch) as (bus, _), pytest.raises(BusTimeout):
        bus.state(BUCKET).get_many(KEYS[WIDE])
