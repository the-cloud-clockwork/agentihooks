"""Reads a record back right after its write was acknowledged, with one of the three servers of its bucket stopped: the
one that led the bucket, so the others elected a leader first."""

import asyncio
import json
import os
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from nats.errors import Error as NatsError

from scripts.events import nats, nats_batch
from scripts.events.config import BusConfig
from tests.events import nats_server

BUCKET, KEY = "readback", "record"
STREAM, SUBJECT = f"KV_{BUCKET}", f"$KV.{BUCKET}.{KEY}"
ROUNDS = 1000
SETTLE_S = 30
DIRECT, LEADER, BATCH = PATHS = ("direct get", "leader get", "get_many")


def _write(bus: Any, value: int) -> int:
    return bus._loop.run(bus._js.publish(SUBJECT, str(value).encode())).seq


def _write_and_get(bus: Any, value: int, direct: bool) -> tuple[int, int, int]:
    async def both() -> tuple[int, int, int]:
        ack = await bus._js.publish(SUBJECT, str(value).encode())
        found = await bus._js.get_msg(STREAM, subject=SUBJECT, direct=direct)
        return ack.seq, found.seq, int(found.data)

    return bus._loop.run(both())


def _write_and_get_many(bus: Any, value: int) -> tuple[int, int, int]:
    written = _write(bus, value)
    [entry] = bus.state(BUCKET).get_many([KEY])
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
            _write_and_get_many(bus, 0)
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
def test_no_batch_or_leader_read_is_older_than_the_last_write_with_one_of_three_servers_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
                    if path == BATCH:
                        written, seq, read = _write_and_get_many(bus, value)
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
    assert (old[LEADER], old[BATCH]) == (0, 0), f"{counts}: {[row for row in rows if row['old']][:10]}"
