"""Lab measurement: what a memory goal just above its live heap costs the reads of a nats-server.

The claim to settle, off the live store: a server that holds a store shaped like the live swarm records and stands
at a memory goal with about a tenth of room above the heap it keeps collects memory without pause, and under the
same reads and writes its single reads take longer and a reader that asks one record after another gets fewer of them
a second than on the same stored data with room above the heap. One real nats-server on a file store, held to four
processors like the live servers one and two and sharing them with three busy processes as on a full machine,
keeps one stream of 1.4 million names with one message each. The
settings restart it on the same stored data: no goal, then by turns a goal a tenth above the kept heap, as the live
servers stood on 27 December 2026, and a goal four tenths above it, three times each. The load of each setting is the same and runs in processes of
its own: two readers that ask for 200 names in one request 60 times a second, a writer of 55 records a second, a
reader of one record after another, and a probe of one record every 20 milliseconds.

Not meant to land: a lab instrument run on its own branch through the Proofs workflow. It ends in a failure so the
table reaches the log.
"""

import asyncio
import json
import os
import random
import statistics
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import nats as nats_py
import pytest
from nats.aio.client import Client
from nats.errors import Error as NatsError

from tests.events.nats_server import binary, free_port

STORE_LIMIT = 1 << 40
START_DEADLINE_S = 300.0
STOP_DEADLINE_S = 120.0
LOAD_DEADLINE_S = 900.0
LOAD_BATCH = 4000
ASK_S = 60.0
STREAM = "KV_lab-records"
PREFIX = "$KV.lab-records."
SUBJECTS = 1_400_000
REWRITES = 60_000
VALUE_BYTES = 400
PROCESSORS = 4
WARM_S = 20.0
MEASURE_S = 60.0
NAMES_AT_ONCE = 200
WIDE_READS_A_SECOND = 60
WIDE_READERS = 2
WRITES_A_SECOND = 55
PROBE_EVERY_S = 0.02
NEAR = 1.10
ROOM = 1.45
GOMEMLIMIT = "GOMEMLIMIT"
GOMAXPROCS = "GOMAXPROCS"
CLK_TCK = os.sysconf("SC_CLK_TCK")
NEIGHBOURS = 3
BUSY_S = 0.0075
REST_S = 0.0025
ROOT = Path(__file__).resolve().parents[2]
MODULE = "tests.lab.test_memory_goal_reads"


def subject(index: int) -> str:
    return f"{PREFIX}agentihooks-inbox-of.{index:07d}.seat-engineer-323133"


class Server:
    def __init__(self, root: Path, store: Path, label: str, env_extra: dict[str, str]) -> None:
        self.log_path = root / f"{label}.log"
        config = root / f"{label}.conf"
        config.write_text(json.dumps({"jetstream": {"store_dir": str(store), "max_file_store": STORE_LIMIT}}))
        env = {key: value for key, value in os.environ.items() if key not in (GOMEMLIMIT, GOMAXPROCS)}
        env[GOMAXPROCS] = str(PROCESSORS)
        env.update(env_extra)
        port, self.monitor = free_port(), free_port()
        command = [binary(), "-c", str(config), "-js", "-a", "127.0.0.1", "-p", str(port), "-m", str(self.monitor)]
        self._log = self.log_path.open("w")
        self.process = subprocess.Popen(
            command, stdout=self._log, stderr=subprocess.STDOUT, env=env, preexec_fn=lambda: _keep_to(SHARED)
        )
        self.pid = self.process.pid
        self.url = f"nats://127.0.0.1:{port}"
        self.began = time.time()
        self._ready()

    def _ready(self) -> None:
        stop = time.monotonic() + START_DEADLINE_S
        while time.monotonic() < stop:
            if self.process.poll() is not None:
                raise RuntimeError(f"nats-server exited with {self.process.returncode} starting up")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.monitor}/healthz", timeout=5) as answer:
                    if json.load(answer).get("status") == "ok":
                        return
            except (OSError, ValueError):
                pass
            time.sleep(0.2)
        raise RuntimeError("nats-server did not turn healthy in time")

    def memory(self) -> dict[str, Any]:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.monitor}/debug/vars", timeout=20) as answer:
            found: dict[str, Any] = json.load(answer)["memstats"]
        return found

    def cpu_seconds(self) -> float:
        text = Path(f"/proc/{self.pid}/stat").read_text()
        fields = text[text.rindex(")") + 2 :].split()
        return (int(fields[11]) + int(fields[12])) / CLK_TCK

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(STOP_DEADLINE_S)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self._log.close()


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
        order = [*range(SUBJECTS), *random.Random(7).choices(range(SUBJECTS), k=REWRITES)]
        stop = time.monotonic() + LOAD_DEADLINE_S
        state: dict[str, Any] = {}
        for first in range(0, len(order), LOAD_BATCH):
            batch = order[first : first + LOAD_BATCH]
            for index in batch:
                await nc.publish(subject(index), payload)
            await nc.flush(timeout=int(ASK_S))
            while (state := await _state(nc)).get("last_seq", 0) < first + len(batch):
                if time.monotonic() > stop:
                    raise RuntimeError(f"{STREAM} stored {state.get('last_seq')} of {first + len(batch)} messages")
                await asyncio.sleep(0.01)
        answered = await _batch(nc, [0, 1, 2])
        if answered != 3:
            raise RuntimeError(f"a request for three names was answered with {answered} messages")
        return state
    finally:
        await nc.close()


async def _batch(nc: Client, picks: list[int]) -> int:
    """How many messages answer one request for the last message of each of picks, before the one that ends it."""
    inbox = nc.new_inbox()
    sub = await nc.subscribe(inbox)
    try:
        body = json.dumps({"multi_last": [subject(index) for index in picks]}).encode()
        await nc.publish(f"$JS.API.DIRECT.GET.{STREAM}", body, reply=inbox)
        count = 0
        while not ((await sub.next_msg(timeout=ASK_S)).headers or {}).get("Status"):
            count += 1
        return count
    finally:
        await sub.unsubscribe()


def _spread(took: list[float]) -> dict[str, float]:
    if not took:
        return {"count": 0, "median_ms": 0.0, "p90_ms": 0.0, "p99_ms": 0.0, "longest_ms": 0.0}
    took = sorted(took)
    return {
        "count": len(took),
        "median_ms": statistics.median(took) * 1000,
        "p90_ms": took[int(len(took) * 0.9)] * 1000,
        "p99_ms": took[int(len(took) * 0.99)] * 1000,
        "longest_ms": took[-1] * 1000,
    }


async def _one(nc: Client, index: int) -> float:
    began = time.monotonic()
    body = json.dumps({"last_by_subj": subject(index)}).encode()
    try:
        await nc.request(f"$JS.API.DIRECT.GET.{STREAM}", body, timeout=ASK_S)
    except NatsError:
        return ASK_S
    return time.monotonic() - began


async def _wide(nc: Client, picks: list[int]) -> float:
    """One request for the last message of each of picks, answered as a batch that ends with a message of status 204."""
    began = time.monotonic()
    inbox = nc.new_inbox()
    done: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    async def got(msg: Any) -> None:
        if (msg.headers or {}).get("Status") and not done.done():
            done.set_result(None)

    sub = await nc.subscribe(inbox, cb=got)
    try:
        body = json.dumps({"multi_last": [subject(index) for index in picks]}).encode()
        await nc.publish(f"$JS.API.DIRECT.GET.{STREAM}", body, reply=inbox)
        await asyncio.wait_for(done, ASK_S)
    except (NatsError, TimeoutError):
        return ASK_S
    finally:
        await sub.unsubscribe()
    return time.monotonic() - began


async def _paced(seconds: float, every: float, ask: Any) -> list[float]:
    """Start one ask every interval whether or not the one before has answered, and return how long each took."""
    took: list[float] = []
    pending: set[asyncio.Task[None]] = set()

    async def run() -> None:
        took.append(await ask())

    ends = time.monotonic() + seconds
    due = time.monotonic()
    while time.monotonic() < ends:
        task = asyncio.ensure_future(run())
        pending.add(task)
        task.add_done_callback(pending.discard)
        due += every
        await asyncio.sleep(max(due - time.monotonic(), 0))
    if pending:
        await asyncio.wait(pending, timeout=ASK_S)
    return took


async def _worker(kind: str, url: str, seconds: float, seed: int) -> dict[str, float]:
    picker = random.Random(seed)
    nc = await nats_py.connect(url, pending_size=64 * 1024 * 1024)
    try:
        if kind == "wide":
            return _spread(
                await _paced(
                    seconds, 1 / WIDE_READS_A_SECOND, lambda: _wide(nc, picker.sample(range(SUBJECTS), NAMES_AT_ONCE))
                )
            )
        if kind == "probe":
            return _spread(await _paced(seconds, PROBE_EVERY_S, lambda: _one(nc, picker.randrange(SUBJECTS))))
        if kind == "write":
            js = nc.jetstream(timeout=ASK_S)
            payload = os.urandom(VALUE_BYTES)

            async def write() -> float:
                began = time.monotonic()
                try:
                    await js.publish(subject(picker.randrange(SUBJECTS)), payload)
                except NatsError:
                    return ASK_S
                return time.monotonic() - began

            return _spread(await _paced(seconds, 1 / WRITES_A_SECOND, write))
        took: list[float] = []
        ends = time.monotonic() + seconds
        while time.monotonic() < ends:
            took.append(await _one(nc, picker.randrange(SUBJECTS)))
        return _spread(took)
    finally:
        await nc.close()


def _cores() -> tuple[set[int], set[int]]:
    """The processors the server shares with its neighbours, and those left to the readers and the writer."""
    allowed = sorted(os.sched_getaffinity(0))
    return set(allowed[:PROCESSORS]), set(allowed[PROCESSORS:]) or set(allowed)


SHARED, APART = _cores()


def _keep_to(cores: set[int]) -> None:
    os.sched_setaffinity(0, cores)


def _start(kind: str, url: str, seconds: float, seed: int) -> subprocess.Popen[str]:
    command = [sys.executable, "-m", MODULE, kind, url, str(seconds), str(seed)]
    cores = SHARED if kind == "neighbour" else APART
    return subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, preexec_fn=lambda: _keep_to(cores))


def _busy(seconds: float) -> dict[str, float]:
    """Use a processor three quarters of the time, as the other pods of a full machine do."""
    ends, spins = time.monotonic() + seconds, 0
    while time.monotonic() < ends:
        until = time.monotonic() + BUSY_S
        while time.monotonic() < until:
            spins += 1
        time.sleep(REST_S)
    return {"count": float(spins)}


@dataclass(frozen=True)
class Setting:
    label: str
    goal: int | None


def _collecting(server: Server, memory: dict[str, Any], at: float) -> float:
    """Processor seconds the server spent collecting since it started, from the share its own page keeps."""
    return float(memory["GCCPUFraction"]) * PROCESSORS * (at - server.began)


def _measure(root: Path, store: Path, setting: Setting) -> dict[str, Any]:
    extra = {GOMEMLIMIT: f"{setting.goal}B"} if setting.goal else {}
    server = Server(root, store, setting.label.replace(" ", "-"), extra)
    try:
        seconds = WARM_S + MEASURE_S
        kinds = [*(["wide"] * WIDE_READERS), "write", *(["neighbour"] * NEIGHBOURS)]
        steady = [_start(kind, server.url, seconds, seed) for seed, kind in enumerate(kinds)]
        time.sleep(WARM_S)
        measured = [_start(kind, server.url, MEASURE_S - 2, 100 + seed) for seed, kind in enumerate(("row", "probe"))]
        before, began, cpu = server.memory(), time.time(), server.cpu_seconds()
        kept: list[int] = []
        goals: list[int] = []
        while time.time() < began + MEASURE_S - 2:
            sample = server.memory()
            kept.append(int(sample["HeapAlloc"]))
            goals.append(int(sample["NextGC"]))
            time.sleep(0.5)
        after, ended, cpu_after = server.memory(), time.time(), server.cpu_seconds()
        found: dict[str, dict[str, float]] = {}
        for kind, process in zip([*kinds, "row", "probe"], [*steady, *measured]):
            out, _ = process.communicate(timeout=seconds + ASK_S * 2)
            found[kind] = json.loads(out.strip().splitlines()[-1])
        span = ended - began
        return {
            "label": setting.label,
            "goal_mib": setting.goal / 1048576 if setting.goal else 0.0,
            "kept_mib": min(kept) / 1048576,
            "next_goal_mib": statistics.median(goals) / 1048576,
            "collections_a_minute": (after["NumGC"] - before["NumGC"]) * 60 / span,
            "pause_ms_a_minute": (after["PauseTotalNs"] - before["PauseTotalNs"]) / 1e6 * 60 / span,
            "collecting_processors": (_collecting(server, after, ended) - _collecting(server, before, began)) / span,
            "server_processors": (cpu_after - cpu) / span,
            "allocated_mib_a_second": (after["TotalAlloc"] - before["TotalAlloc"]) / 1048576 / span,
            "overhead": int(after["Sys"]) - int(after["HeapIdle"]) - int(after["HeapAlloc"]),
            "in_a_row_a_second": found["row"]["count"] / (MEASURE_S - 2),
            "found": found,
        }
    finally:
        server.stop()


def _report(meta: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    out = [
        "### What a memory goal just above the kept heap costs the reads of a message server (lab)",
        f"nats-server: {meta.get('version')}, held to processors {sorted(SHARED)} of a machine of {os.cpu_count()}, "
        f"which {NEIGHBOURS} busy processes share at three quarters of a processor each; readers on the others",
        f"stored: {meta.get('loaded', {}).get('messages')} messages on {meta.get('loaded', {}).get('num_subjects')} "
        f"names, {meta.get('loaded', {}).get('bytes')} bytes, {meta.get('loaded', {}).get('num_deleted')} deleted places",
        "",
        "| Setting | Goal MiB | Heap kept MiB | Next goal MiB | Collections a minute | Processors collecting | "
        "Processors in all | Allocated MiB/s | One after another, reads/s | Its read median/p90/p99 ms | "
        "Probe read median/p90/p99 ms | 200 names median/p90 ms | Write median/p90 ms |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        found = row["found"]
        out.append(
            f"| {row['label']} | {row['goal_mib']:.0f} | {row['kept_mib']:.0f} | {row['next_goal_mib']:.0f} | "
            f"{row['collections_a_minute']:.0f} | {row['collecting_processors']:.2f} | {row['server_processors']:.2f} | "
            f"{row['allocated_mib_a_second']:.0f} | {row['in_a_row_a_second']:.0f} | "
            f"{found['row']['median_ms']:.2f}/{found['row']['p90_ms']:.2f}/{found['row']['p99_ms']:.2f} | "
            f"{found['probe']['median_ms']:.2f}/{found['probe']['p90_ms']:.2f}/{found['probe']['p99_ms']:.2f} | "
            f"{found['wide']['median_ms']:.1f}/{found['wide']['p90_ms']:.1f} | "
            f"{found['write']['median_ms']:.2f}/{found['write']['p90_ms']:.2f} |"
        )
    return "\n".join(out)


@pytest.mark.timeout(1700)
def test_memory_goal_reads(tmp_path: Path) -> None:
    store = tmp_path / "store"
    version = subprocess.run([binary(), "--version"], capture_output=True, text=True, check=True).stdout.strip()
    meta: dict[str, Any] = {"version": version}
    rows: list[dict[str, Any]] = []
    try:
        loader = Server(tmp_path, store, "load", {})
        try:
            meta["loaded"] = asyncio.run(_load(loader.url))
        finally:
            loader.stop()
        rows.append(_measure(tmp_path, store, Setting("no goal, first and warming", None)))
        kept, overhead = rows[0]["next_goal_mib"] * 1048576 / 2, rows[0]["overhead"]
        for turn in ("first", "second", "third"):
            rows.append(_measure(tmp_path, store, Setting(f"a tenth above, {turn}", int(overhead + kept * NEAR))))
            rows.append(_measure(tmp_path, store, Setting(f"four tenths above, {turn}", int(overhead + kept * ROOM))))
    finally:
        report = _report(meta, rows)
        print(report)
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a") as handle:
                handle.write(report + "\n")
    pytest.fail("Lab measurement finished; not meant to land.\n" + report, pytrace=False)


if __name__ == "__main__":
    if sys.argv[1] == "neighbour":
        print(json.dumps(_busy(float(sys.argv[3]))))
    else:
        print(json.dumps(asyncio.run(_worker(sys.argv[1], sys.argv[2], float(sys.argv[3]), int(sys.argv[4])))))
