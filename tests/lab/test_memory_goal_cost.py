"""Lab measurement: what a Go memory goal (GOMEMLIMIT) costs a nats-server JetStream file store.

The claim to settle: GOMEMLIMIT makes the Go runtime collect garbage without pause and drop file-store
blocks the server just loaded, so it burns processor time and loads the same blocks again under read load.
There is no collection counter on a live server, so this runs one real nats-server on a file store, loads a
key value bucket shaped like the live records, then repeats the backup's read pass under no goal and under
goals near the peak memory seen without one, each on the SAME stored data.

Not meant to land: this is a throwaway lab instrument run on its own branch through the Proofs workflow,
never as part of the regular suite.
"""

import asyncio
import json
import os
import random
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import nats as nats_py
import pytest

from tests.events.nats_server import binary

# --- Scale -------------------------------------------------------------------------------------------------------
# Live cluster: ~530k keys, ~1.33M stored messages (history included), ~1.35GB, values ~1KB.
# Scaled to 1/10 so the whole lab (one load plus seven read passes) fits the 15 minute focused-tests budget
# without a local calibration run (none are allowed on this workstation).
LIVE_KEYS = 530_000
LIVE_MESSAGES = 1_330_000
SCALE = 0.1
KEYS = round(LIVE_KEYS * SCALE)
TARGET_MESSAGES = round(LIVE_MESSAGES * SCALE)
VALUE_BYTES = 1024
HISTORY = 10  # revisions kept per key; comfortably above the ~1.5 extra writes/key this scale averages
BUCKET = "lab_records"
STORE_LIMIT = 1 << 40  # accounting ceiling only, not a preallocation (same constant tests/events/nats_server.py uses)

READERS = 32  # concurrent direct GETs over one connection, matching the backup's read pass
LOAD_CONCURRENCY = 128
WRITE_HZ = 60  # the live write rate, independent of the data scale

GOMEMLIMIT = "GOMEMLIMIT"
GC_LINE = re.compile(r"^gc \d")
CLK_TCK = os.sysconf("SC_CLK_TCK")
START_DEADLINE_S = 30.0
STOP_DEADLINE_S = 30.0


def _version() -> str:
    return subprocess.run([binary(), "--version"], capture_output=True, text=True, check=True).stdout.strip()


def _config(store: Path) -> dict[str, Any]:
    return {"jetstream": {"store_dir": str(store), "max_file_store": STORE_LIMIT}}


def _wait_url(ports_file: Path, process: subprocess.Popen[bytes], deadline_s: float = START_DEADLINE_S) -> str:
    stop = time.monotonic() + deadline_s
    while time.monotonic() < stop:
        if process.poll() is not None:
            raise RuntimeError(f"nats-server exited with {process.returncode} starting up")
        try:
            found: str = json.loads(ports_file.read_text())["nats"][0]
            return found
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(0.02)
    raise RuntimeError("nats-server did not publish its listener in time")


class Server:
    """One nats-server on `store`, with `env_extra` layered over a GOMEMLIMIT-free environment."""

    def __init__(self, root: Path, store: Path, label: str, env_extra: dict[str, str]) -> None:
        self.label = label
        self.log_path = root / f"{label}.log"
        ports_dir = root / f"ports-{label}"
        ports_dir.mkdir(parents=True, exist_ok=True)
        config_path = root / f"{label}.conf"
        config_path.write_text(json.dumps(_config(store)))
        env = {key: value for key, value in os.environ.items() if key != GOMEMLIMIT}
        env["GODEBUG"] = "gctrace=1"
        env.update(env_extra)
        command = [
            binary(),
            "-c",
            str(config_path),
            "-js",
            "-a",
            "127.0.0.1",
            "-p",
            "-1",
            "--ports_file_dir",
            str(ports_dir),
        ]
        self._log = self.log_path.open("w")
        self.process = subprocess.Popen(command, stdout=self._log, stderr=subprocess.STDOUT, env=env)
        self.pid = self.process.pid
        name = Path(binary()).name
        self.url = _wait_url(ports_dir / f"{name}_{self.pid}.ports", self.process)

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(STOP_DEADLINE_S)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self._log.close()


def _cpu_seconds(pid: int) -> float:
    text = Path(f"/proc/{pid}/stat").read_text()
    after = text[text.rindex(")") + 2 :]
    fields = after.split()
    utime, stime = int(fields[11]), int(fields[12])
    return (utime + stime) / CLK_TCK


def _io_counters(pid: int) -> dict[str, int]:
    text = Path(f"/proc/{pid}/io").read_text()
    found: dict[str, int] = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        found[key.strip()] = int(value)
    return found


def _peak_rss_kb(pid: int) -> int:
    text = Path(f"/proc/{pid}/status").read_text()
    for line in text.splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    return 0


def _gc_lines(log_path: Path) -> int:
    try:
        text = log_path.read_text(errors="replace")
    except FileNotFoundError:
        return 0
    return sum(1 for line in text.splitlines() if GC_LINE.match(line))


def _key(index: int) -> str:
    return f"rec.{index:07d}"


async def _load(url: str) -> dict[str, Any]:
    """Load KEYS keys once, then rewrite enough of them to reach TARGET_MESSAGES, and report what landed."""
    nc = await nats_py.connect(url)
    try:
        js = nc.jetstream()
        await js.create_key_value(bucket=BUCKET, history=HISTORY, direct=True)
        kv = await js.key_value(BUCKET)
        sem = asyncio.Semaphore(LOAD_CONCURRENCY)

        async def put(key: str) -> None:
            async with sem:
                await kv.put(key, os.urandom(VALUE_BYTES))

        keys = [_key(index) for index in range(KEYS)]
        await asyncio.gather(*(put(key) for key in keys))
        rewrites = random.choices(keys, k=max(TARGET_MESSAGES - KEYS, 0))
        await asyncio.gather(*(put(key) for key in rewrites))
        info = await js.stream_info(f"KV_{BUCKET}")
        return {"messages": info.state.messages, "bytes": info.state.bytes}
    finally:
        await nc.close()


async def _read_pass(url: str) -> None:
    """The backup's read pass: a direct GET of every key, 32 of them concurrent, over one connection."""
    nc = await nats_py.connect(url)
    try:
        js = nc.jetstream()
        kv = await js.key_value(BUCKET)
        sem = asyncio.Semaphore(READERS)

        async def get_one(key: str) -> None:
            async with sem:
                await kv.get(key)

        await asyncio.gather(*(get_one(_key(index)) for index in range(KEYS)))
    finally:
        await nc.close()


async def _writer(url: str, stop: asyncio.Event) -> int:
    """~WRITE_HZ writes a second to random keys of the bucket, until `stop` is set."""
    nc = await nats_py.connect(url)
    count = 0
    try:
        js = nc.jetstream()
        kv = await js.key_value(BUCKET)
        interval = 1.0 / WRITE_HZ
        while not stop.is_set():
            began = time.monotonic()
            await kv.put(_key(random.randrange(KEYS)), os.urandom(VALUE_BYTES))
            count += 1
            await asyncio.sleep(max(0.0, interval - (time.monotonic() - began)))
    finally:
        await nc.close()
    return count


async def _read_pass_with_writer(url: str) -> int:
    stop = asyncio.Event()
    writer_task = asyncio.ensure_future(_writer(url, stop))
    try:
        await _read_pass(url)
    finally:
        stop.set()
    return await writer_task


def _run_pass(root: Path, store: Path, label: str, env_extra: dict[str, str], with_writer: bool) -> dict[str, Any]:
    server = Server(root, store, label, env_extra)
    try:
        time.sleep(0.5)  # let the server settle before the baseline read
        gc_before = _gc_lines(server.log_path)
        cpu_before = _cpu_seconds(server.pid)
        io_before = _io_counters(server.pid)
        start = time.monotonic()
        if with_writer:
            writes = asyncio.run(_read_pass_with_writer(server.url))
        else:
            asyncio.run(_read_pass(server.url))
            writes = 0
        wall_s = time.monotonic() - start
        cpu_after = _cpu_seconds(server.pid)
        io_after = _io_counters(server.pid)
        gc_after = _gc_lines(server.log_path)
        peak_kb = _peak_rss_kb(server.pid)
        return {
            "label": label,
            "gomemlimit": env_extra.get(GOMEMLIMIT, "(none)"),
            "wall_s": wall_s,
            "cpu_s": cpu_after - cpu_before,
            "gc": gc_after - gc_before,
            "rchar": io_after["rchar"] - io_before["rchar"],
            "read_bytes": io_after["read_bytes"] - io_before["read_bytes"],
            "peak_kb": peak_kb,
            "writer_writes": writes,
        }
    finally:
        server.stop()


def _row(figures: dict[str, Any]) -> str:
    return (
        f"| {figures['label']} | {figures['gomemlimit']} | {figures['wall_s']:.2f} | {figures['cpu_s']:.2f} | "
        f"{figures['gc']} | {figures['rchar']} | {figures['read_bytes']} | {figures['peak_kb'] / 1024:.1f} | "
        f"{figures['writer_writes']} |"
    )


def _table(meta: dict[str, Any], results: list[dict[str, Any]]) -> str:
    header = (
        "| setting | GOMEMLIMIT | wall s | server cpu s | collections | rchar bytes | read_bytes | peak MiB | writer writes |\n"
        "|---|---|---|---|---|---|---|---|---|"
    )
    rows = "\n".join(_row(figures) for figures in results)
    lines = [
        "### NATS memory-goal cost (lab)",
        f"nats-server: {meta.get('version', '?')}",
        f"scale: 1/{round(1 / SCALE)} of the live store ({KEYS} keys, target {TARGET_MESSAGES} messages, "
        f"{VALUE_BYTES}B values)",
        f"loaded: {meta.get('loaded_messages', '?')} messages, {meta.get('loaded_bytes', '?')} bytes on disk",
        f"peak RSS without a goal (basis for b/c/d): {meta.get('peak_bytes_a', '?')} bytes",
        header,
        rows,
    ]
    return "\n".join(lines)


@pytest.mark.timeout(840)
def test_memory_goal_cost(tmp_path: Path) -> None:
    """Measure the read-pass cost of GOMEMLIMIT at several goals relative to the peak memory seen without one."""
    root = tmp_path
    store = root / "store"
    meta: dict[str, Any] = {"version": _version()}
    results: list[dict[str, Any]] = []
    try:
        loader = Server(root, store, "load", {})
        try:
            loaded = asyncio.run(_load(loader.url))
        finally:
            loader.stop()
        meta["loaded_messages"] = loaded["messages"]
        meta["loaded_bytes"] = loaded["bytes"]

        a1 = _run_pass(root, store, "a1 no goal", {}, False)
        a2 = _run_pass(root, store, "a2 no goal (repeat)", {}, False)
        results += [a1, a2]

        peak_bytes = max(a1["peak_kb"], a2["peak_kb"]) * 1024
        meta["peak_bytes_a"] = peak_bytes

        for fraction, name in ((0.80, "b 0.80x peak"), (0.65, "c 0.65x peak"), (0.50, "d 0.50x peak")):
            target = int(peak_bytes * fraction)
            results.append(_run_pass(root, store, name, {GOMEMLIMIT: f"{target}B"}, False))

        results.append(_run_pass(root, store, "a no goal + writer", {}, True))
        c_target = int(peak_bytes * 0.65)
        results.append(_run_pass(root, store, "c 0.65x peak + writer", {GOMEMLIMIT: f"{c_target}B"}, True))
    finally:
        table = _table(meta, results)
        print(table)
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a") as handle:
                handle.write(table + "\n")

    pytest.fail(
        "Lab measurement finished; this is a lab instrument, not meant to land. Table:\n" + table, pytrace=False
    )
