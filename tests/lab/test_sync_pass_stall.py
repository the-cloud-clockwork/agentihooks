"""Lab measurement: what the periodic sync pass of a stream's file store costs the readers of that stream.

The claim to settle, off the live store: every sync interval a nats-server forces the files of each stream to the disk
while it holds locks of that stream, so reads, direct reads, state questions and writes of the stream wait as long as
the disk takes, and the waits follow the configured interval. One real nats-server on a file store holds a stream
shaped like the live lab records: 38657 subjects of 2000 bytes, one message a subject, rewritten at 30 messages a
second. Each setting restarts the server on the same stored data with another sync interval, with and without a delay
put on every fsync call by strace.

Not meant to land: a lab instrument run on its own branch through the Proofs workflow. It ends in a failure so the
table reaches the log.
"""

import asyncio
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import tarfile
import time
import urllib.request
from pathlib import Path
from typing import Any

import nats as nats_py
import pytest
from nats.aio.client import Client
from nats.errors import Error as NatsError

from tests.events.nats_server import binary

STORE_LIMIT = 1 << 40
START_DEADLINE_S = 120.0
STOP_DEADLINE_S = 60.0
ASK_S = 60.0
STREAM = "KV_lab-records"
PREFIX = "$KV.lab-records."
SUBJECTS = 38_657
VALUE_BYTES = 2000
WRITES_A_SECOND = 30
LEADER_READERS = 3
PAUSE_S = 0.01
WAIT_S = 0.05
GROUP_GAP_S = 1.0
DELAY_MS = 500
WARNING = re.compile(r"\[WRN\]")
SYNC_CALL = re.compile(r"^\d+\s+(\d+\.\d+)\s+(?:<\.\.\. )?f(?:data)?sync.*<(\d+\.\d+)>$")
SETTINGS = (("6s", 0, 40.0), ("15s", 0, 50.0), ("6s", DELAY_MS, 40.0), ("15s", DELAY_MS, 50.0), ("2m", DELAY_MS, 40.0))
OTHER = "v2.15.0"
OTHER_SETTINGS = (("6s", 0, 40.0), ("6s", DELAY_MS, 40.0))
RELEASE = "https://github.com/nats-io/nats-server/releases/download/{0}/nats-server-{0}-linux-amd64.tar.gz"


def _subject(index: int) -> str:
    return f"{PREFIX}item.{index:07d}"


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


def _other(root: Path) -> str:
    """The server of the version OTHER, fetched from its release; empty when it cannot be had."""
    fetched = root / "other"
    fetched.mkdir(exist_ok=True)
    packed = fetched / "server.tar.gz"
    try:
        with urllib.request.urlopen(RELEASE.format(OTHER), timeout=120) as answer:
            packed.write_bytes(answer.read())
        with tarfile.open(packed) as archive:
            archive.extractall(fetched, filter="data")
    except (OSError, tarfile.TarError):
        return ""
    return next((str(found) for found in fetched.rglob("nats-server") if found.is_file()), "")


class Server:
    def __init__(
        self, root: Path, store: Path, label: str, interval: str, tracer: str, delay_ms: int, program: str = ""
    ) -> None:
        self.log_path = root / f"{label}.log"
        self.calls_path = root / f"{label}.calls"
        self._ports = root / f"ports-{label}"
        self._ports.mkdir(parents=True, exist_ok=True)
        config = root / f"{label}.conf"
        jetstream = {"store_dir": str(store), "max_file_store": STORE_LIMIT, "sync_interval": interval}
        config.write_text(json.dumps({"jetstream": jetstream}))
        command = [
            program or binary(),
            "-c",
            str(config),
            "-a",
            "127.0.0.1",
            "-p",
            "-1",
            "--ports_file_dir",
            str(self._ports),
        ]
        if tracer:
            watched = ["-f", "-ttt", "-T", "-e", "trace=fsync,fdatasync", "-o", str(self.calls_path)]
            if "--seccomp-bpf" in subprocess.run([tracer, "--help"], capture_output=True, text=True).stdout:
                watched.insert(0, "--seccomp-bpf")
            if delay_ms:
                watched += ["-e", f"inject=fsync,fdatasync:delay_enter={delay_ms * 1000}"]
            command = [tracer, *watched, *command]
        self._log = self.log_path.open("w")
        self.process = subprocess.Popen(command, stdout=self._log, stderr=subprocess.STDOUT)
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

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(STOP_DEADLINE_S)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self._log.close()

    def log_lines(self) -> list[str]:
        return self.log_path.read_text(errors="replace").splitlines()

    def sync_calls(self) -> list[tuple[float, float]]:
        """Each fsync the server made as its begin, in seconds since the epoch, and its length."""
        if not self.calls_path.exists():
            return []
        calls: list[tuple[float, float]] = []
        for line in self.calls_path.read_text(errors="replace").splitlines():
            if found := SYNC_CALL.match(line):
                stamp, took = float(found[1]), float(found[2])
                calls.append((stamp - took if "resumed" in line else stamp, took))
        return sorted(calls)


async def _state(nc: Client) -> dict[str, Any]:
    reply = await nc.request(f"$JS.API.STREAM.INFO.{STREAM}", b"", timeout=ASK_S)
    found: dict[str, Any] = json.loads(reply.data)
    return found.get("state", {})


async def _load(url: str) -> dict[str, Any]:
    nc = await nats_py.connect(url, pending_size=256 * 1024 * 1024)
    try:
        js = nc.jetstream(timeout=ASK_S)
        await js.add_stream(name=STREAM, subjects=[f"{PREFIX}>"], max_msgs_per_subject=1, allow_direct=True)
        payload = os.urandom(VALUE_BYTES)
        for index in range(SUBJECTS):
            await nc.publish(_subject(index), payload)
            if index % 2000 == 0:
                await nc.flush(timeout=int(ASK_S))
        await nc.flush(timeout=int(ASK_S))
        stop = time.monotonic() + START_DEADLINE_S
        while (state := await _state(nc)).get("messages", 0) < SUBJECTS:
            if time.monotonic() > stop:
                raise RuntimeError(f"{STREAM} holds {state.get('messages')} of {SUBJECTS} messages")
            await asyncio.sleep(0.5)
        return state
    finally:
        await nc.close()


async def _traffic(url: str, seconds: float) -> dict[str, list[tuple[float, float]]]:
    """Every request of the run as its begin and its length, by kind, each asker on a connection of its own."""
    seen: dict[str, list[tuple[float, float]]] = {"leader read": [], "direct read": [], "stream state": [], "write": []}
    ends = time.monotonic() + seconds
    payload = os.urandom(VALUE_BYTES)

    async def asker(kind: str, subject: str, pause: float, keyed: bool) -> None:
        nc = await nats_py.connect(url)
        try:
            while time.monotonic() < ends:
                key = _subject(random.randrange(SUBJECTS))
                body = json.dumps({"last_by_subj": key}).encode() if keyed else b""
                began, clock = time.time(), time.monotonic()
                try:
                    if kind == "write":
                        await nc.request(key, payload, timeout=ASK_S)
                    else:
                        await nc.request(subject, body, timeout=ASK_S)
                    seen[kind].append((began, time.monotonic() - clock))
                except NatsError:
                    seen[kind].append((began, ASK_S))
                await asyncio.sleep(pause)
        finally:
            await nc.close()

    askers = [asker("leader read", f"$JS.API.STREAM.MSG.GET.{STREAM}", PAUSE_S, True) for _ in range(LEADER_READERS)]
    askers.append(asker("direct read", f"$JS.API.DIRECT.GET.{STREAM}", PAUSE_S, True))
    askers.append(asker("stream state", f"$JS.API.STREAM.INFO.{STREAM}", PAUSE_S, False))
    askers.append(asker("write", "", 1 / WRITES_A_SECOND, False))
    await asyncio.gather(*askers)
    return seen


def _groups(spans: list[tuple[float, float]]) -> list[tuple[float, float, int]]:
    """Spans that follow each other within GROUP_GAP_S as one group: its begin, its end and how many it holds."""
    groups: list[tuple[float, float, int]] = []
    for began, took in sorted(spans):
        if groups and began - groups[-1][1] < GROUP_GAP_S:
            first, last, count = groups[-1]
            groups[-1] = (first, max(last, began + took), count + 1)
        else:
            groups.append((began, began + took, 1))
    return groups


def _slowest(samples: list[tuple[float, float]], begin: float, end: float) -> float:
    return max((took for began, took in samples if began <= end and began + took >= begin), default=0.0)


def _setting(
    root: Path, store: Path, setting: tuple[str, int, float], tracer: str, version: str, program: str = ""
) -> dict[str, Any]:
    interval, delay_ms, seconds = setting
    label = f"{version}-interval-{interval}-delay-{delay_ms}"
    server = Server(root, store, label, interval, tracer, delay_ms, program)
    try:
        started = time.time()
        seen = asyncio.run(_traffic(server.url, seconds))
        ended = time.time()
    finally:
        server.stop()
    calls = [(began, took) for began, took in server.sync_calls() if started <= began <= ended]
    passes = _groups(calls)
    inside = [
        {kind: _slowest(samples, first, last) for kind, samples in seen.items()} | {"at": first - started}
        for first, last, _ in passes
    ]
    calm = {
        kind: max(
            (
                took
                for began, took in samples
                if not any(began <= last + 0.2 and began + took >= first - 0.2 for first, last, _ in passes)
            ),
            default=0.0,
        )
        for kind, samples in seen.items()
    }
    waits = _groups([sample for sample in seen["leader read"] if sample[1] >= WAIT_S])
    return {
        "version": version,
        "interval": interval,
        "delay_ms": delay_ms,
        "seconds": seconds,
        "seen": seen,
        "calls": calls,
        "passes": [(first - started, last - first, count) for first, last, count in passes],
        "inside": inside,
        "calm": calm,
        "waits": [(first - started, last - first, count) for first, last, count in waits],
        "warnings": [line for line in server.log_lines() if WARNING.search(line)],
    }


def _line(samples: list[tuple[float, float]]) -> str:
    took = [length for _, length in samples] or [0.0]
    over = {limit: sum(1 for length in took if length >= limit) for limit in (0.1, 1.0, 2.0)}
    return (
        f"{len(samples)} asked, median {statistics.median(took) * 1000:.1f} ms, slowest {max(took) * 1000:.0f} ms, "
        f"at least 100 ms {over[0.1]}, at least 1 s {over[1.0]}, at least 2 s {over[2.0]}"
    )


def _report(meta: dict[str, Any], settings: list[dict[str, Any]]) -> str:
    out = ["### What the sync pass of a stream's file store costs its readers (lab)"]
    out.append(f"nats-server: {meta.get('version')}; strace: {meta.get('tracer')}; {OTHER}: {meta.get('other')}")
    loaded = meta.get("loaded", {})
    out.append(
        f"loaded: {loaded.get('messages')} messages, {loaded.get('num_subjects')} subjects, {loaded.get('bytes')} bytes"
    )
    for found in settings:
        out.append("")
        out.append(
            f"#### server {found['version']}, sync interval {found['interval']}, delay on each fsync {found['delay_ms']} ms, "
            f"{found['seconds']:.0f} s with {WRITES_A_SECOND} writes a second"
        )
        for kind, samples in found["seen"].items():
            out.append(f"- {kind}: {_line(samples)}")
        lengths = [took for _, took in found["calls"]] or [0.0]
        out.append(
            f"- fsync calls of the server: {len(found['calls'])}, longest {max(lengths) * 1000:.0f} ms, in "
            f"{len(found['passes'])} groups"
        )
        for (at, length, count), inside in zip(found["passes"], found["inside"]):
            slow = ", ".join(f"{kind} {took * 1000:.0f} ms" for kind, took in inside.items() if kind != "at")
            out.append(f"  group at second {at:.1f}, {length:.2f} s long, {count} calls; slowest meanwhile: {slow}")
        out.append(
            "  slowest outside every group: " + ", ".join(f"{k} {v * 1000:.0f} ms" for k, v in found["calm"].items())
        )
        waits = found["waits"]
        begins = " ".join(f"{at:.1f}" for at, _, _ in waits)
        gaps = " ".join(f"{later[0] - earlier[0]:.1f}" for earlier, later in zip(waits, waits[1:]))
        out.append(f"- waits of leader reads of {WAIT_S * 1000:.0f} ms or more begin at second: {begins or 'none'}")
        out.append(f"  seconds from one to the next: {gaps or 'none'}")
        out.append(f"- warnings in the server log: {len(found['warnings'])}")
        for line in found["warnings"][:6]:
            out.append(f"  log: {line[:240]}")
    return "\n".join(out)


@pytest.mark.timeout(840)
def test_sync_pass_stall(tmp_path: Path) -> None:
    store = tmp_path / "store"
    version = subprocess.run([binary(), "--version"], capture_output=True, text=True, check=True).stdout.strip()
    tracer, how = _tracer(tmp_path)
    meta: dict[str, Any] = {"version": version, "tracer": how}
    settings: list[dict[str, Any]] = []
    try:
        loader = Server(tmp_path, store, "load", "2m", "", 0)
        try:
            meta["loaded"] = asyncio.run(_load(loader.url))
        finally:
            loader.stop()
        for interval, delay_ms, seconds in SETTINGS:
            if delay_ms and not tracer:
                continue
            settings.append(_setting(tmp_path, store, (interval, delay_ms, seconds), tracer, "on the path"))
        other = _other(tmp_path)
        meta["other"] = "fetched" if other else "not to be had"
        for interval, delay_ms, seconds in OTHER_SETTINGS if other else ():
            if delay_ms and not tracer:
                continue
            try:
                settings.append(_setting(tmp_path, store, (interval, delay_ms, seconds), tracer, OTHER, other))
            except (RuntimeError, OSError, NatsError) as error:
                meta["other"] = f"failed: {type(error).__name__}: {error}"[:200]
                break
    finally:
        report = _report(meta, settings)
        print(report)
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a") as handle:
                handle.write(report + "\n")
    pytest.fail("Lab measurement finished; not meant to land.\n" + report, pytrace=False)
