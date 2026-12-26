"""Lab measurement, not meant to land: how many blocks one rewrite of a record opens after a nats-server was killed.

The claim, off the live store: a store that was never killed finds the older copy of a rewritten record in one block; a
store that rebuilt itself after a kill walks from the block of an old copy to the real one at the first rewrite of each
record, a clean restart keeps that state, and the first rewrite repairs the record.
"""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import tarfile
import time
import urllib.request
import warnings
from pathlib import Path
from typing import Any

import nats as nats_py
import pytest
from nats.aio.client import Client
from nats.errors import Error as NatsError
from nats.js.api import DiscardPolicy, StreamConfig

STORE_LIMIT = 1 << 40
START_DEADLINE_S = 600.0
STOP_DEADLINE_S = 120.0
ASK_S = 120.0
STREAM = "KV_lab-records"
PREFIX = "$KV.lab-records."
FILL_BYTES = 256_000
RECORD_BYTES = 600
MIDDLE_BLOCKS = 20
BLOCKS = 40
OPEN_DELAY_MS = 20
FSS_EXPIRY_S = 150.0
NEAR = 3
VERSIONS = ("v2.15.0", "v2.15.4")
REBUILD = ("will rebuild", "Detected skew")
RELEASE = "https://github.com/nats-io/nats-server/releases/download/{0}/nats-server-{0}-linux-amd64.tar.gz"


def _tracer(root: Path) -> str:
    if found := shutil.which("strace"):
        return found
    fetched = root / "strace"
    fetched.mkdir(exist_ok=True)
    quiet: dict[str, Any] = {"capture_output": True, "text": True, "timeout": 180, "cwd": fetched}
    try:
        if os.geteuid() == 0:
            subprocess.run(["apt-get", "update"], **quiet)
        subprocess.run(["apt-get", "download", "strace"], **quiet)
        for package in fetched.glob("strace_*.deb"):
            subprocess.run(["dpkg", "-x", str(package), str(fetched)], **quiet)
    except (OSError, subprocess.SubprocessError):
        return ""
    unpacked = fetched / "usr" / "bin" / "strace"
    return str(unpacked) if unpacked.exists() else ""


def _server(root: Path, version: str) -> str:
    fetched = root / f"server-{version}"
    fetched.mkdir(exist_ok=True)
    packed = fetched / "server.tar.gz"
    try:
        with urllib.request.urlopen(RELEASE.format(version), timeout=120) as answer:
            packed.write_bytes(answer.read())
        with tarfile.open(packed) as archive:
            archive.extractall(fetched, filter="data")
    except (OSError, tarfile.TarError):
        return ""
    return next((str(found) for found in fetched.rglob("nats-server") if found.is_file()), "")


class Server:
    def __init__(self, root: Path, store: Path, label: str, tracer: str, program: str) -> None:
        self.log_path = root / f"{label}.log"
        self.calls_path = root / f"{label}.calls"
        self._pid = root / f"{label}.pid"
        self._ports = root / f"ports-{label}"
        self._ports.mkdir(parents=True, exist_ok=True)
        config = root / f"{label}.conf"
        jetstream = {"store_dir": str(store), "max_file_store": STORE_LIMIT}
        config.write_text(json.dumps({"jetstream": jetstream, "pid_file": str(self._pid)}))
        command = [program, "-c", str(config), "-a", "127.0.0.1", "-p", "-1", "--ports_file_dir", str(self._ports)]
        watched = ["-f", "-ttt", "-e", "trace=openat", "-o", str(self.calls_path)]
        watched += ["-e", f"inject=openat:delay_enter={OPEN_DELAY_MS * 1000}"]
        self._log = self.log_path.open("w")
        self.process = subprocess.Popen([tracer, *watched, *command], stdout=self._log, stderr=subprocess.STDOUT)
        self.url = self._listening()

    def _listening(self) -> str:
        stop = time.monotonic() + START_DEADLINE_S
        while time.monotonic() < stop:
            if self.process.poll() is not None:
                raise RuntimeError(f"nats-server exited with {self.process.returncode}: {self.log_lines()[-5:]}")
            for ports in self._ports.glob("*.ports"):
                try:
                    found: str = json.loads(ports.read_text())["nats"][0]
                    return found
                except (json.JSONDecodeError, KeyError, IndexError):
                    pass
            time.sleep(0.05)
        raise RuntimeError("nats-server did not publish its listener in time")

    def log_lines(self) -> list[str]:
        return self.log_path.read_text(errors="replace").splitlines()

    def rebuilt(self) -> bool:
        return any(word in line for line in self.log_lines() for word in REBUILD)

    def _signal(self, number: int) -> None:
        os.kill(int(self._pid.read_text().strip()), number)
        self.process.wait(STOP_DEADLINE_S)
        self._log.close()

    def kill(self) -> None:
        self._signal(signal.SIGKILL)

    def stop(self) -> None:
        self._signal(signal.SIGTERM)

    def opened(self, since: float, until: float) -> int:
        blocks: set[str] = set()
        for line in self.calls_path.read_text(errors="replace").splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3 or ".blk" not in parts[2] or not parts[2].startswith("openat("):
                continue
            try:
                at = float(parts[1])
            except ValueError:
                continue
            if since <= at <= until and STREAM in parts[2]:
                blocks.add(parts[2].split('"')[1])
        return len(blocks)


async def _connected(url: str) -> Client:
    stop = time.monotonic() + START_DEADLINE_S
    while True:
        try:
            nc = await nats_py.connect(url, connect_timeout=5, allow_reconnect=False)
            await nc.jetstream(timeout=ASK_S).account_info()
            return nc
        except (NatsError, OSError, asyncio.TimeoutError):
            if time.monotonic() > stop:
                raise
            await asyncio.sleep(0.2)


def _blocks(store: Path) -> int:
    return len([found for found in store.rglob("*.blk") if STREAM in str(found)])


async def _filled(url: str, store: Path) -> None:
    nc = await _connected(url)
    js = nc.jetstream(timeout=ASK_S)
    config = StreamConfig(
        name=STREAM,
        subjects=[f"{PREFIX}>"],
        max_msgs_per_subject=1,
        discard=DiscardPolicy.NEW,
        deny_delete=True,
        allow_direct=True,
    )
    await js.add_stream(config)
    records = [f"{PREFIX}record.{name}" for name in ("one", "two", "three", "other")]
    number = 0
    for goal in (0, MIDDLE_BLOCKS, BLOCKS):
        while _blocks(store) < goal:
            await js.publish(f"{PREFIX}fill.{number:06d}", os.urandom(FILL_BYTES), stream=STREAM)
            number += 1
        for subject in records:
            await js.publish(subject, os.urandom(RECORD_BYTES), stream=STREAM)
    await nc.close()


async def _rewritten(server: Server, name: str) -> tuple[int, float, float]:
    """The blocks one rewrite of the record opened, its seconds and the longest wait of a read beside it."""
    nc = await _connected(server.url)
    js = nc.jetstream(timeout=ASK_S)
    await js.stream_info(STREAM)
    waits: list[float] = []
    done = asyncio.Event()

    async def read() -> None:
        body = json.dumps({"last_by_subj": f"{PREFIX}record.other"}).encode()
        while not done.is_set():
            began = time.monotonic()
            await nc.request(f"$JS.API.DIRECT.GET.{STREAM}", body, timeout=ASK_S)
            waits.append(time.monotonic() - began)
            await asyncio.sleep(0.005)

    await nc.request(f"$JS.API.DIRECT.GET.{STREAM}", json.dumps({"last_by_subj": f"{PREFIX}record.other"}).encode())
    await asyncio.sleep(0.2)
    reader = asyncio.ensure_future(read())
    await asyncio.sleep(0.05)
    since, clock = time.time(), time.monotonic()
    await js.publish(f"{PREFIX}record.{name}", os.urandom(RECORD_BYTES), stream=STREAM)
    took = time.monotonic() - clock
    await asyncio.sleep(0.05)
    until = time.time()
    done.set()
    await reader
    await nc.close()
    return server.opened(since, until), took, max(waits, default=0.0)


async def _one_more(url: str) -> None:
    nc = await _connected(url)
    await nc.jetstream(timeout=ASK_S).publish(f"{PREFIX}fill.last", os.urandom(FILL_BYTES), stream=STREAM)
    await nc.close()


def _measured(root: Path, version: str, tracer: str, program: str) -> list[tuple[str, bool, int, int, float, float]]:
    store = root / f"store-{version}"
    rows: list[tuple[str, bool, int, int, float, float]] = []

    def row(step: str, server: Server, name: str) -> None:
        opened, took, waited = asyncio.run(_rewritten(server, name))
        rows.append((step, server.rebuilt(), _blocks(store), opened, took, waited))

    server = Server(root, store, f"{version}-fill", tracer, program)
    asyncio.run(_filled(server.url, store))
    server.stop()
    server = Server(root, store, f"{version}-never-killed", tracer, program)
    row("never killed, clean restart, rewrite of record one", server, "one")
    asyncio.run(_one_more(server.url))
    server.kill()
    server = Server(root, store, f"{version}-after-kill", tracer, program)
    asyncio.run(_connected(server.url))
    time.sleep(FSS_EXPIRY_S)
    row("killed, first rewrite of record two", server, "two")
    server.stop()
    server = Server(root, store, f"{version}-clean-after-kill", tracer, program)
    row("killed, then clean restart, second rewrite of record two", server, "two")
    row("killed, then clean restart, first rewrite of record three", server, "three")
    server.stop()
    return rows


def test_a_killed_store_walks_its_blocks_at_the_first_rewrite_of_a_record(tmp_path: Path) -> None:
    tracer = _tracer(tmp_path)
    if not tracer:
        pytest.fail("strace is needed to count the block files a write opens")
    table: list[str] = []
    found: dict[str, list[tuple[str, bool, int, int, float, float]]] = {}
    for version in VERSIONS:
        program = _server(tmp_path, version)
        if not program:
            pytest.fail(f"nats-server {version} could not be fetched")
        found[version] = _measured(tmp_path, version, tracer, program)
        for step, rebuilt, blocks, opened, took, waited in found[version]:
            table.append(
                f"{version} | {step} | rebuild line {'yes' if rebuilt else 'no'} | blocks {blocks} | opened {opened}"
                f" | write {took * 1000:.0f} ms | longest read {waited * 1000:.0f} ms"
            )
    text = "\n".join(table)
    warnings.warn(f"first write after a kill, {OPEN_DELAY_MS} ms put on each file open:\n{text}", stacklevel=1)
    for version, rows in found.items():
        never, first, second, third = rows
        assert never[3] <= NEAR and not never[1], f"{version}: a store never killed walked\n{text}"
        assert first[1], f"{version}: the killed store did not rebuild\n{text}"
        assert first[3] >= BLOCKS // 2, f"{version}: the first rewrite after the kill did not walk\n{text}"
        assert second[3] <= NEAR, f"{version}: the first rewrite did not repair the record\n{text}"
        assert third[3] >= BLOCKS // 2 and not third[1], f"{version}: a clean restart repaired the store\n{text}"
