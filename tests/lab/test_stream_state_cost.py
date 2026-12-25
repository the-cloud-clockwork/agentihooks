"""Lab measurement: what a stream state question with a subject filter costs a nats-server.

The claims to settle, off the live store: a question that names the whole bucket holds the server for seconds,
delays other requests, each on a connection of its own, and adds memory on top of a server that sits on its memory goal; a question that names one
key's staged parts, or all staged parts, is cheap. One real nats-server on a file store holds two streams shaped
like the live ones: the inbox state stream, 248 thousand subjects in 449 thousand messages of 650 bytes, and the
hub versions bucket, 811 thousand subjects in 1.38 million messages of 190 bytes. Each setting restarts the server
on the same stored data.

Not meant to land: a lab instrument run on its own branch through the Proofs workflow. It ends in a failure so the
table reaches the log.
"""

import asyncio
import json
import os
import random
import re
import statistics
import subprocess
import threading
import time
from dataclasses import dataclass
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
LOAD_DEADLINE_S = 420.0
ASK_S = 90.0
STAGED_GROUPS = 100
STAGED_PARTS = 3
AT_ONCE = 8
GOAL_SHARE = 0.9
GOMEMLIMIT = "GOMEMLIMIT"
GC_LINE = re.compile(r"^gc \d")
WARNING = re.compile(r"\[WRN\]")
CLK_TCK = os.sysconf("SC_CLK_TCK")


@dataclass(frozen=True)
class Shape:
    label: str
    stream: str
    prefix: str
    subjects: int
    messages: int
    value_bytes: int

    def subject(self, index: int) -> str:
        return f"{self.prefix}item.{index:07d}.seat-expert-16"

    def staged(self, group: int, part: int) -> str:
        return f"{self.prefix}_chunks.{group:032x}.7.{group + 1:032x}.{part}"


INBOX = Shape(
    "inbox state",
    "LAB-INBOX",
    "agentihooks.7269672d67726164652d737761726d.state.inbox.",
    248_000,
    449_000,
    650,
)
VERSIONS = Shape("hub versions", "KV_lab-versions", "$KV.lab-versions.", 811_000, 1_380_000, 190)
SHAPES = (INBOX, VERSIONS)


class Server:
    def __init__(self, root: Path, store: Path, label: str, env_extra: dict[str, str]) -> None:
        self.log_path = root / f"{label}.log"
        ports = root / f"ports-{label}"
        ports.mkdir(parents=True, exist_ok=True)
        config = root / f"{label}.conf"
        config.write_text(json.dumps({"jetstream": {"store_dir": str(store), "max_file_store": STORE_LIMIT}}))
        env = {key: value for key, value in os.environ.items() if key != GOMEMLIMIT}
        env["GODEBUG"] = "gctrace=1"
        env.update(env_extra)
        command = [binary(), "-c", str(config), "-js", "-a", "127.0.0.1", "-p", "-1", "--ports_file_dir", str(ports)]
        self._log = self.log_path.open("w")
        self.process = subprocess.Popen(command, stdout=self._log, stderr=subprocess.STDOUT, env=env)
        self.pid = self.process.pid
        self.url = self._listening(ports / f"{Path(binary()).name}_{self.pid}.ports")

    def _listening(self, ports_file: Path) -> str:
        stop = time.monotonic() + START_DEADLINE_S
        while time.monotonic() < stop:
            if self.process.poll() is not None:
                raise RuntimeError(f"nats-server exited with {self.process.returncode} starting up")
            try:
                found: str = json.loads(ports_file.read_text())["nats"][0]
                return found
            except (FileNotFoundError, json.JSONDecodeError):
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


class Memory:
    def __init__(self, pid: int) -> None:
        self._pid = pid
        self.samples: list[tuple[float, float]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(0.1):
            self.samples.append((time.monotonic(), _rss_mib(self._pid)))

    def at(self, moment: float) -> float:
        before = [value for stamp, value in self.samples if stamp <= moment]
        return before[-1] if before else 0.0

    def peak(self, begin: float, end: float) -> float:
        return max((value for stamp, value in self.samples if begin <= stamp <= end), default=0.0)

    def series(self, begin: float, end: float) -> str:
        buckets: dict[int, float] = {}
        for stamp, value in self.samples:
            if begin <= stamp <= end:
                second = int(stamp - begin)
                buckets[second] = max(buckets.get(second, 0.0), value)
        return " ".join(f"{buckets[second]:.0f}" for second in sorted(buckets))

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()


def _rss_mib(pid: int) -> float:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    return 0.0


def _cpu_seconds(pid: int) -> float:
    text = Path(f"/proc/{pid}/stat").read_text()
    fields = text[text.rindex(")") + 2 :].split()
    return (int(fields[11]) + int(fields[12])) / CLK_TCK


async def _state(nc: Client, stream: str) -> dict[str, Any]:
    reply = await nc.request(f"$JS.API.STREAM.INFO.{stream}", b"", timeout=ASK_S)
    found: dict[str, Any] = json.loads(reply.data)
    return found.get("state", {})


async def _load(url: str) -> dict[str, dict[str, Any]]:
    nc = await nats_py.connect(url, pending_size=256 * 1024 * 1024)
    try:
        js = nc.jetstream(timeout=ASK_S)
        loaded: dict[str, dict[str, Any]] = {}
        for shape in SHAPES:
            await js.add_stream(
                name=shape.stream, subjects=[f"{shape.prefix}>"], max_msgs_per_subject=64, allow_direct=True
            )
            payload = os.urandom(shape.value_bytes)
            order = list(range(shape.subjects))
            order += random.choices(range(shape.subjects), k=shape.messages - shape.subjects)
            for sent, index in enumerate(order, 1):
                await nc.publish(shape.subject(index), payload)
                if sent % 2000 == 0:
                    await nc.flush(timeout=int(ASK_S))
            for group in range(STAGED_GROUPS):
                for part in range(STAGED_PARTS):
                    await nc.publish(shape.staged(group, part), payload)
            await nc.flush(timeout=int(ASK_S))
            wanted = shape.messages + STAGED_GROUPS * STAGED_PARTS
            stop = time.monotonic() + LOAD_DEADLINE_S
            while (state := await _state(nc, shape.stream)).get("messages", 0) < wanted:
                if time.monotonic() > stop:
                    raise RuntimeError(f"{shape.stream} holds {state.get('messages')} of {wanted} messages")
                await asyncio.sleep(0.5)
            loaded[shape.label] = state
        return loaded
    finally:
        await nc.close()


async def _ask(nc: Client, stream: str, wanted: str) -> tuple[float, bytes]:
    began = time.monotonic()
    body = json.dumps({"subjects_filter": wanted}).encode()
    try:
        reply = await nc.request(f"$JS.API.STREAM.INFO.{stream}", body, timeout=ASK_S)
    except NatsError:
        return ASK_S, b""
    return time.monotonic() - began, reply.data


async def _repeat(nc: Client, stream: str, wanted: str, times: int) -> list[float]:
    return [(await _ask(nc, stream, wanted))[0] for _ in range(times)]


def _bystanders(shape: Shape, other: Shape) -> dict[str, tuple[str, bytes]]:
    last = json.dumps({"last_by_subj": shape.subject(17)}).encode()
    elsewhere = json.dumps({"last_by_subj": other.subject(17)}).encode()
    return {
        "read same stream": (f"$JS.API.STREAM.MSG.GET.{shape.stream}", last),
        "read other stream": (f"$JS.API.STREAM.MSG.GET.{other.stream}", elsewhere),
        "direct read same stream": (f"$JS.API.DIRECT.GET.{shape.stream}", last),
        "state other stream": (f"$JS.API.STREAM.INFO.{other.stream}", b""),
        "write same stream": (shape.subject(23), b"x"),
        "write other stream": (other.subject(23), b"x"),
        "direct read other stream": (f"$JS.API.DIRECT.GET.{other.stream}", elsewhere),
    }


def _watch(
    url: str, kinds: dict[str, tuple[str, bytes]], stop: threading.Event, found: dict[str, list[tuple[float, float]]]
) -> None:
    async def one(kind: str, subject: str, body: bytes) -> None:
        nc = await nats_py.connect(url)
        try:
            while not stop.is_set():
                began = time.monotonic()
                try:
                    await nc.request(subject, body, timeout=ASK_S)
                    found[kind].append((began, time.monotonic() - began))
                except NatsError:
                    found[kind].append((began, ASK_S))
                await asyncio.sleep(0.02)
        finally:
            await nc.close()

    async def run() -> None:
        await asyncio.gather(*(one(kind, subject, body) for kind, (subject, body) in kinds.items()))

    asyncio.run(run())


def _slowest(samples: list[tuple[float, float]], begin: float, end: float) -> float:
    return max(
        (took for began, took in samples if begin <= began <= end or began <= begin <= began + took), default=0.0
    )


def _ms(values: list[float]) -> str:
    return f"{statistics.median(values) * 1000:.1f}/{max(values) * 1000:.1f}"


async def _measure(url: str, pid: int, memory: Memory, shape: Shape, other: Shape) -> dict[str, Any]:
    nc = await nats_py.connect(url, pending_size=256 * 1024 * 1024)
    try:
        await _state(nc, shape.stream)
        whole = f"{shape.prefix}>"
        narrow = await _repeat(nc, shape.stream, f"{shape.prefix}_chunks.{5:032x}.>", 5)
        staged = await _repeat(nc, shape.stream, f"{shape.prefix}_chunks.>", 5)
        stop = threading.Event()
        kinds = _bystanders(shape, other)
        seen: dict[str, list[tuple[float, float]]] = {kind: [] for kind in kinds}
        watcher = threading.Thread(target=_watch, args=(url, kinds, stop, seen), daemon=True)
        watcher.start()
        try:
            await asyncio.sleep(3)
            cpu_before = _cpu_seconds(pid)
            one_begin = time.monotonic()
            first, data = await _ask(nc, shape.stream, whole)
            one_end = time.monotonic()
            await asyncio.sleep(2)
            again = await _repeat(nc, shape.stream, whole, 2)
            await asyncio.sleep(2)
            many_begin = time.monotonic()
            many = await asyncio.gather(*(_ask(nc, shape.stream, whole) for _ in range(AT_ONCE)))
            many_end = time.monotonic()
            cpu_after = _cpu_seconds(pid)
            await asyncio.sleep(5)
            rest_end = time.monotonic()
        finally:
            stop.set()
            watcher.join(ASK_S)
        page: dict[str, Any] = json.loads(data) if data else {}
        calm = {kind: _slowest(samples, 0.0, one_begin - 0.001) for kind, samples in seen.items()}
        return {
            "shape": shape.label,
            "narrow_ms": _ms(narrow),
            "staged_ms": _ms(staged),
            "whole_s": " ".join(f"{took:.2f}" for took in [first, *again]),
            "reply_mb": len(data) / 1e6,
            "listed": len(page.get("state", {}).get("subjects") or {}),
            "total": page.get("total", 0),
            "limit": page.get("limit", 0),
            "many_s": f"{min(took for took, _ in many):.2f} to {max(took for took, _ in many):.2f}",
            "cpu_s": cpu_after - cpu_before,
            "rss_before": memory.at(one_begin),
            "rss_one": memory.peak(one_begin, one_end + 1),
            "rss_many": memory.peak(many_begin, many_end + 1),
            "rss_after": memory.at(rest_end),
            "series_one": memory.series(one_begin - 1, one_end + 2),
            "series_many": memory.series(many_begin - 1, many_end + 4),
            "calm": calm,
            "one": {kind: _slowest(samples, one_begin, one_end) for kind, samples in seen.items()},
            "many": {kind: _slowest(samples, many_begin, many_end) for kind, samples in seen.items()},
        }
    finally:
        await nc.close()


def _setting(root: Path, store: Path, label: str, env_extra: dict[str, str]) -> dict[str, Any]:
    server = Server(root, store, label, env_extra)
    memory = Memory(server.pid)
    try:
        rows = []
        for shape, other in ((INBOX, VERSIONS), (VERSIONS, INBOX)):
            rows.append(asyncio.run(_measure(server.url, server.pid, memory, shape, other)))
        lines = server.log_lines()
        return {
            "label": label,
            "goal": env_extra.get(GOMEMLIMIT, "none"),
            "rows": rows,
            "rest_mib": rows[0]["rss_before"],
            "collections": sum(1 for line in lines if GC_LINE.match(line)),
            "warnings": [line for line in lines if WARNING.search(line)],
        }
    finally:
        memory.stop()
        server.stop()


def _report(meta: dict[str, Any], settings: list[dict[str, Any]]) -> str:
    out = ["### Cost of a stream state question with a subject filter (lab)", f"nats-server: {meta.get('version')}"]
    for label, state in meta.get("loaded", {}).items():
        out.append(
            f"loaded {label}: {state.get('messages')} messages, {state.get('num_subjects')} subjects, "
            f"{state.get('bytes')} bytes"
        )
    for setting in settings:
        out.append("")
        out.append(
            f"#### setting {setting['label']}, memory goal {setting['goal']}, "
            f"collections {setting['collections']}, warnings in the server log {len(setting['warnings'])}"
        )
        for row in setting["rows"]:
            out.append(
                f"- {row['shape']}: one key's staged parts {row['narrow_ms']} ms median/max; all staged parts "
                f"{row['staged_ms']} ms; whole bucket {row['whole_s']} s, reply {row['reply_mb']:.1f} MB with "
                f"{row['listed']} of {row['total']} subjects, limit {row['limit']}; {AT_ONCE} at once "
                f"{row['many_s']} s; server processor {row['cpu_s']:.1f} s"
            )
            out.append(
                f"  memory MiB: before {row['rss_before']:.0f}, peak during one {row['rss_one']:.0f}, peak during "
                f"{AT_ONCE} at once {row['rss_many']:.0f}, five seconds after {row['rss_after']:.0f}"
            )
            out.append(f"  memory per second around one question: {row['series_one']}")
            out.append(f"  memory per second around {AT_ONCE} at once: {row['series_many']}")
            for kind in row["calm"]:
                out.append(
                    f"  slowest {kind}: calm {row['calm'][kind] * 1000:.1f} ms, during one "
                    f"{row['one'][kind] * 1000:.1f} ms, during {AT_ONCE} at once {row['many'][kind] * 1000:.1f} ms"
                )
        for line in setting["warnings"][:12]:
            out.append(f"  log: {line[:260]}")
    return "\n".join(out)


@pytest.mark.timeout(840)
def test_stream_state_cost(tmp_path: Path) -> None:
    store = tmp_path / "store"
    version = subprocess.run([binary(), "--version"], capture_output=True, text=True, check=True).stdout.strip()
    meta: dict[str, Any] = {"version": version}
    settings: list[dict[str, Any]] = []
    try:
        loader = Server(tmp_path, store, "load", {})
        try:
            meta["loaded"] = asyncio.run(_load(loader.url))
        finally:
            loader.stop()
        settings.append(_setting(tmp_path, store, "no goal", {}))
        goal = int(settings[0]["rest_mib"] * GOAL_SHARE * 1024 * 1024)
        settings.append(_setting(tmp_path, store, "goal below rest", {GOMEMLIMIT: f"{goal}B"}))
    finally:
        report = _report(meta, settings)
        print(report)
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a") as handle:
                handle.write(report + "\n")
    pytest.fail("Lab measurement finished; not meant to land.\n" + report, pytrace=False)
