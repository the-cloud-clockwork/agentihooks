"""Lab measurement: what one read of many records costs every other reader of the stream.

The claim to settle, off the live store: a nats-server answers a read that names many subjects inside one hold of the
stream's lock for readers and loads the whole block of each subject it names; a write that comes meanwhile waits for
that hold to end, and every read that comes after the write waits behind it. So the readers of a stream wait as long
as the blocks of one wide read take to load, while the plain state of the stream is still answered at once.

One real nats-server on a file store holds a bucket made as the records client makes the live one. KEYS records lie
one in each block, FILL records of filler between them. Each setting starts the server again on the same stored data
and waits until its memory holds no block of them, then reads the same KEYS records: in one request, in requests of
fewer keys, and through the records client as it is. With strace each open of a file takes OPEN_MS longer, which
stands for a block read from a disk the file cache does not cover. Meanwhile one asker each reads another record
directly, reads it from the leader, asks the plain state and writes a record.

Not meant to land: a lab instrument run on its own branch through the Proofs workflow. It ends in a failure so the
table reaches the log.
"""

import asyncio
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import threading
import time
from collections.abc import Callable
from itertools import batched
from pathlib import Path
from typing import Any

import nats as nats_py
import pytest
from nats.errors import Error as NatsError

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox.record_store import Answering
from scripts.inbox.records import GATE
from tests.events.nats_server import binary

STORE_LIMIT = 1 << 40
START_DEADLINE_S = 180.0
STOP_DEADLINE_S = 90.0
ASK_S = 60.0
BUCKET = "lab-records"
STREAM = f"KV_{BUCKET}"
PREFIX = f"$KV.{BUCKET}."
OTHER = "other"
KEYS = 64
FILL = 2000
FILL_BYTES = 2100
VALUE_BYTES = 400
OPEN_MS = 60
COLD_S = 12.0
CALM_S = 2.0
PAUSE_S = 0.01
WRITE_PAUSE_S = 0.05
SLOW = re.compile(r"took too long")
BLOCK_OPEN = re.compile(r"^\d+\s+(\d+\.\d+)\s+openat\([^\"]*\"[^\"]*\.blk\"")

Seen = dict[str, list[tuple[float, float]]]
Read = Callable[[Answering], int]


def _wanted(index: int) -> str:
    return f"wanted.{index:04d}"


def _tracer(root: Path) -> tuple[str, str]:
    """The strace to run the server under and how it was found; empty when none can be had."""
    if found := shutil.which("strace"):
        return found, "on the path"
    fetched = root / "strace"
    fetched.mkdir(exist_ok=True)
    quiet: dict[str, Any] = {"capture_output": True, "text": True, "timeout": 180, "cwd": fetched}
    try:
        if os.geteuid() == 0:
            subprocess.run(["apt-get", "update"], **quiet)
        subprocess.run(["apt-get", "download", "strace"], **quiet)
        for package in fetched.glob("strace_*.deb"):
            subprocess.run(["dpkg", "-x", str(package), str(fetched)], **quiet)
    except (OSError, subprocess.SubprocessError) as error:
        return "", f"not to be had: {type(error).__name__}: {error}"
    unpacked = fetched / "usr" / "bin" / "strace"
    return (str(unpacked), "fetched as a package") if unpacked.exists() else ("", "not to be had")


class Server:
    def __init__(self, root: Path, store: Path, label: str, tracer: str, open_ms: int) -> None:
        self.log_path = root / f"{label}.log"
        self.calls_path = root / f"{label}.calls"
        self._pid_path = root / f"{label}.pid"
        self._ports = root / f"ports-{label}"
        self._ports.mkdir(parents=True, exist_ok=True)
        config = root / f"{label}.conf"
        jetstream = {"store_dir": str(store), "max_file_store": STORE_LIMIT, "sync_interval": "10m"}
        config.write_text(json.dumps({"jetstream": jetstream}))
        command = [binary(), "-c", str(config), "-a", "127.0.0.1", "-p", "-1", "-P", str(self._pid_path)]
        command += ["--ports_file_dir", str(self._ports)]
        if tracer:
            watched = ["-f", "-ttt", "-e", "trace=openat", "-o", str(self.calls_path)]
            if "--seccomp-bpf" in subprocess.run([tracer, "--help"], capture_output=True, text=True).stdout:
                watched.insert(0, "--seccomp-bpf")
            if open_ms:
                watched += ["-e", f"inject=openat:delay_enter={open_ms * 1000}"]
            command = [tracer, *watched, *command]
        self._log = self.log_path.open("w")
        self.process = subprocess.Popen(command, stdout=self._log, stderr=subprocess.STDOUT)
        self.url = self._listening()
        self.pid = int(self._pid_path.read_text().strip())

    def _listening(self) -> str:
        stop = time.monotonic() + START_DEADLINE_S
        while time.monotonic() < stop:
            if self.process.poll() is not None:
                raise RuntimeError(f"nats-server exited with {self.process.returncode}: {self.log_lines()[-5:]}")
            for ports in self._ports.glob("*.ports"):
                try:
                    found: str = json.loads(ports.read_text())["nats"][0]
                    if self._pid_path.exists():
                        return found
                except (json.JSONDecodeError, KeyError, IndexError):
                    pass
            time.sleep(0.05)
        raise RuntimeError("nats-server did not publish its listener in time")

    def read_bytes(self) -> int:
        """The bytes the server has read from files and sockets so far, as the kernel counts them."""
        try:
            lines = Path(f"/proc/{self.pid}/io").read_text().splitlines()
        except OSError:
            return 0
        return next((int(line.split()[1]) for line in lines if line.startswith("rchar:")), 0)

    def block_opens(self, begin: float, end: float) -> int:
        if not self.calls_path.exists():
            return -1
        opens = 0
        for line in self.calls_path.read_text(errors="replace").splitlines():
            if (found := BLOCK_OPEN.match(line)) and begin <= float(found[1]) <= end:
                opens += 1
        return opens

    def stop(self) -> None:
        """End the server itself and not its tracer, so it stores its state and the next start reads no block."""
        try:
            os.kill(self.pid, signal.SIGTERM)
        except OSError:
            self.process.terminate()
        try:
            self.process.wait(STOP_DEADLINE_S)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self._log.close()

    def log_lines(self) -> list[str]:
        return self.log_path.read_text(errors="replace").splitlines()


async def _state(nc: Any) -> dict[str, Any]:
    reply = await nc.request(f"$JS.API.STREAM.INFO.{STREAM}", b"", timeout=ASK_S)
    found: dict[str, Any] = json.loads(reply.data)
    return found.get("state", {})


async def _fill(url: str) -> dict[str, Any]:
    nc = await nats_py.connect(url, pending_size=512 * 1024 * 1024)
    try:
        filler = os.urandom(FILL_BYTES)
        for key in range(KEYS):
            await nc.publish(PREFIX + _wanted(key), os.urandom(VALUE_BYTES))
            for index in range(FILL):
                await nc.publish(f"{PREFIX}fill.{key:04d}.{index:05d}", filler)
            await nc.flush(timeout=int(ASK_S))
            stop = time.monotonic() + START_DEADLINE_S
            while (state := await _state(nc)).get("messages", 0) < (key + 1) * (FILL + 1):
                if time.monotonic() > stop:
                    raise RuntimeError(f"{STREAM} holds {state.get('messages')} of {(key + 1) * (FILL + 1)} messages")
                await asyncio.sleep(0.02)
        return await _state(nc)
    finally:
        await nc.close()


def _load(url: str) -> dict[str, Any]:
    """Make the bucket as the client does, fill it, then store the gate and the record the askers read last, so both
    lie in the newest block."""
    bus = open_bus(BusConfig(backend="nats", url=url))
    try:
        records = Answering(bus, BUCKET)
        records.provision()
        state = asyncio.run(_fill(url))
        records.run(lambda step: step.put(GATE, b"open"))
        records.run(lambda step: step.put(OTHER, b"one"))
        return state
    finally:
        bus.close()


async def _traffic(url: str, stop: threading.Event) -> Seen:
    """Every request of the run as its begin and its length, by kind, each asker on a connection of its own."""
    seen: Seen = {"direct read": [], "leader read": [], "stream state": [], "write": []}
    body = json.dumps({"last_by_subj": PREFIX + OTHER}).encode()
    value = os.urandom(200)

    async def asker(kind: str, subject: str, payload: bytes, pause: float) -> None:
        nc = await nats_py.connect(url)
        try:
            count = 0
            while not stop.is_set():
                count += 1
                target = subject or f"{PREFIX}live.{time.time_ns()}.{count}"
                began, clock = time.time(), time.monotonic()
                try:
                    await nc.request(target, payload, timeout=ASK_S)
                    seen[kind].append((began, time.monotonic() - clock))
                except NatsError:
                    seen[kind].append((began, ASK_S))
                await asyncio.sleep(pause)
        finally:
            await nc.close()

    await asyncio.gather(
        asker("direct read", f"$JS.API.DIRECT.GET.{STREAM}", body, PAUSE_S),
        asker("leader read", f"$JS.API.STREAM.MSG.GET.{STREAM}", body, PAUSE_S),
        asker("stream state", f"$JS.API.STREAM.INFO.{STREAM}", b"", PAUSE_S),
        asker("write", "", value, WRITE_PAUSE_S),
    )
    return seen


def _in_requests(size: int) -> Read:
    """Read the wanted records in requests of size subjects, as many at once as the client lets a connection ask."""

    def read(records: Answering) -> int:
        subjects = [PREFIX + _wanted(index) for index in range(KEYS)]

        async def ask() -> int:
            answers = await asyncio.gather(*(records._together([*page]) for page in batched(subjects, size)))  # pyright: ignore[reportPrivateUsage]
            return sum(len(held) for held, _, _ in answers)

        found: int = records._run(ask())  # pyright: ignore[reportPrivateUsage]
        return found

    return read


def _client_many(records: Answering) -> int:
    found = records.many([_wanted(index) for index in range(KEYS)])
    return sum(1 for record in found.values() if record.value is not None)


def _client_below(records: Answering) -> int:
    return len(records.below("wanted"))


def _setting(root: Path, store: Path, label: str, tracer: str, open_ms: int, read: Read) -> dict[str, Any]:
    server = Server(root, store, re.sub(r"\W+", "-", label), tracer, open_ms)
    stop = threading.Event()
    seen: Seen = {}
    traffic = threading.Thread(target=lambda: seen.update(asyncio.run(_traffic(server.url, stop))))
    try:
        bus = open_bus(BusConfig(backend="nats", url=server.url))
        try:
            records = Answering(bus, BUCKET)
            traffic.start()
            time.sleep(COLD_S)
            before, began, clock = server.read_bytes(), time.time(), time.monotonic()
            found = read(records)
            took = time.monotonic() - clock
            ended, after = time.time(), server.read_bytes()
            time.sleep(CALM_S)
        finally:
            stop.set()
            if traffic.is_alive():
                traffic.join(ASK_S + 10)
            bus.close()
    finally:
        server.stop()
    return {
        "label": label,
        "open_ms": open_ms,
        "took": took,
        "found": found,
        "opens": server.block_opens(began, ended),
        "megabytes": (after - before) / 1e6,
        "inside": {
            kind: [length for at, length in spans if at <= ended and at + length >= began]
            for kind, spans in seen.items()
        },
        "calm": {kind: [length for at, length in spans if at + length < began] for kind, spans in seen.items()},
        "slow": [line for line in server.log_lines() if SLOW.search(line)],
    }


def _line(took: list[float]) -> str:
    took = took or [0.0]
    over = {limit: sum(1 for length in took if length >= limit) for limit in (0.5, 2.0)}
    return (
        f"{len(took)} asked, median {statistics.median(took) * 1000:.1f} ms, slowest {max(took) * 1000:.0f} ms, "
        f"at least 0.5 s {over[0.5]}, at least 2 s {over[2.0]}"
    )


def _report(meta: dict[str, Any], settings: list[dict[str, Any]]) -> str:
    out = ["### What one read of many records costs the other readers of the stream (lab)"]
    out.append(f"nats-server: {meta.get('version')}; strace: {meta.get('tracer')}")
    loaded = meta.get("loaded", {})
    out.append(
        f"loaded: {loaded.get('messages')} messages, {loaded.get('bytes')} bytes; {KEYS} wanted records, "
        f"{FILL} filler records of {FILL_BYTES} bytes after each"
    )
    for found in settings:
        out.append("")
        out.append(
            f"#### {found['label']}, {found['open_ms']} ms put on each open of a file: the read took "
            f"{found['took']:.2f} s and found {found['found']} of {KEYS}; the server opened {found['opens']} block "
            f"files and read {found['megabytes']:.0f} MB"
        )
        for kind, took in found["inside"].items():
            out.append(f"- {kind} during the read: {_line(took)}")
        calm = ", ".join(f"{kind} {max(took or [0.0]) * 1000:.0f} ms" for kind, took in found["calm"].items())
        out.append(f"- slowest before the read: {calm}")
        out.append(f"- slow lines in the server log: {len(found['slow'])}")
        for line in found["slow"][:3]:
            out.append(f"  log: {line[:220]}")
    return "\n".join(out)


@pytest.mark.timeout(1200)
def test_wide_read_hold(tmp_path: Path) -> None:
    store = tmp_path / "store"
    version = subprocess.run([binary(), "--version"], capture_output=True, text=True, check=True).stdout.strip()
    tracer, how = _tracer(tmp_path)
    meta: dict[str, Any] = {"version": version, "tracer": how}
    delay = OPEN_MS if tracer else 0
    plan: list[tuple[str, int, Read]] = [
        ("one request of all records, no delay", 0, _in_requests(KEYS)),
        ("one request of all records", delay, _in_requests(KEYS)),
        ("requests of 16 records", delay, _in_requests(16)),
        ("requests of 8 records", delay, _in_requests(8)),
        ("requests of 4 records", delay, _in_requests(4)),
        ("requests of 1 record", delay, _in_requests(1)),
        ("the records client, many keys", delay, _client_many),
        ("the records client, all below a name", delay, _client_below),
    ]
    settings: list[dict[str, Any]] = []
    try:
        loader = Server(tmp_path, store, "load", "", 0)
        try:
            meta["loaded"] = _load(loader.url)
        finally:
            loader.stop()
        for label, open_ms, read in plan:
            try:
                settings.append(_setting(tmp_path, store, label, tracer, open_ms, read))
            except (RuntimeError, OSError, NatsError, TimeoutError) as error:
                meta["tracer"] = f"{meta['tracer']}; {label} failed: {type(error).__name__}: {error}"[:600]
    finally:
        report = _report(meta, settings)
        print(report)
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a") as handle:
                handle.write(report + "\n")
    pytest.fail("Lab measurement finished; not meant to land.\n" + report, pytrace=False)
