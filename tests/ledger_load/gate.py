"""Ten clients write and read a scratch ledger server holding a ledger the size of the live one; red past budget."""

import argparse
import ast
import collections
import importlib.util
import inspect
import itertools
import json
import math
import os
import socket
import statistics
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, BinaryIO, TextIO

from scripts.swarm_ledger import ledger_server
from scripts.swarm_ledger.api.client import ResourceClient
from scripts.swarm_ledger.repository.sqlite import DATABASE, SQLiteLedgerRepository

if importlib.util.find_spec("scripts.swarm_ledger.api_service"):
    from scripts.swarm_ledger import api_service
else:
    api_service = None

authority, core = ledger_server.authority, ledger_server.core
ROOT = Path(ledger_server.__file__).resolve().parents[2]
SLUG = "load-gate"
TASKS = 1000
PHASES = 60
FOLLOWUPS = 800
CHAT = 500
ALERTS = 50
COMMENTS = 3
LEDGER_BYTES = 5_000_000
CLIENTS = 10
LIVE_PEAK_WRITES_PER_MINUTE = 29
HEADROOM = 2
TIMEOUT_S = 10.0
SWEEPS = 2
READS_PER_SECOND = 1.0
WRITE_P95_S = 2.0
CPU_CORES = 1.0
READ_CPU_CORES = 1.0
CPU_WINDOW_S = 10
RESOURCE_WARMUP_S = 20
RESOURCE_WINDOW_S = 60
THREAD_GROWTH = 8
RSS_GROWTH_KIB = 65_536
MIN_WRITES = 0.9
SERVER_WAIT_S = 60.0
STDERR_TAIL_LINES = 200
ALERT_QUIET_MS = 3_600_000
WRITE_BREACH = "write p95"
PAIRED_READ = False
BUDGETS = {
    "WRITE_P95_S": min,
    "CPU_CORES": min,
    "READ_CPU_CORES": min,
    "CPU_WINDOW_S": min,
    "RESOURCE_WARMUP_S": min,
    "RESOURCE_WINDOW_S": max,
    "THREAD_GROWTH": min,
    "RSS_GROWTH_KIB": min,
    "LEDGER_BYTES": max,
    "CLIENTS": max,
    "LIVE_PEAK_WRITES_PER_MINUTE": max,
    "HEADROOM": max,
    "MIN_WRITES": max,
    "READS_PER_SECOND": max,
    "SWEEPS": max,
}
RELAYS: dict[int, threading.Thread] = {}
WORDS = "the swarm keeps every task with its comments proof and the work that landed for the operator".split()


def text(count: int) -> str:
    return " ".join(WORDS[n % len(WORDS)] for n in range(count))


def comment(prefix: str, n: int, at: int) -> dict:
    return {"id": f"c-{prefix}-{n}", "by": f"ci@ab0000-{n % CLIENTS:04d}", "at": at, "text": text(40)}


def task(n: int, at: int, description: str) -> dict:
    return {
        "id": f"t{n}",
        "title": text(14),
        "description": description,
        "phase": f"p{n % PHASES}",
        "lane": "ci" if n % 3 else "eng",
        "state": "done" if n % 4 else "open",
        "claimed_by": "",
        "depends_on": [],
        "territory": ["scripts/swarm_ledger", "tests/swarm_ledger"],
        "kind": "code",
        "done": bool(n % 4),
        "comments": [comment(f"t{n}", k, at) for k in range(COMMENTS)],
    }


def alert(n: int, at: int) -> dict:
    return {
        "id": f"al-{n}",
        "text": text(30),
        "source": "sync",
        "target": "master",
        "state": "done" if n % 2 else "open",
        "at": at,
        "rev": 1,
        "writer": f"ci@ab0000-{n % CLIENTS:04d}",
        "item": f"tasks/t{n}",
        "last_refused_at": at - ALERT_QUIET_MS if n % 4 == 0 else at,
    }


def document(at: int, description: str = "") -> dict:
    doc = {
        "title": "Load gate ledger",
        "overview": text(120),
        "sources": [],
        "phases": [
            {"id": f"p{n}", "description": text(80), "done": False, "comments": [comment(f"p{n}", 0, at)]}
            for n in range(PHASES)
        ],
        "questions": [],
        "notes": [],
        "chat": [{"id": f"m-{n}", "by": "operator", "at": at, "text": text(30)} for n in range(CHAT)],
        "followups": [{"id": f"f-{n}", "text": text(50), "comments": []} for n in range(FOLLOWUPS)],
        "tasks": [task(n, at, description) for n in range(TASKS)],
        "alerts": [alert(n, at) for n in range(ALERTS)],
    }
    events = [
        {"rev": 1, "at": at, "by": "operator", "kind": "comment", "target": f"tasks/t{n % TASKS}", "text": text(20)}
        for n in range(core.EVENTS_KEPT)
    ]
    return {**core.normalize(doc), "_meta": {"rev": 1, "stamps": {}, "events": events, "updated_at": at}}


def size(doc: dict) -> int:
    return len(json.dumps(doc, ensure_ascii=False).encode())


def full_size(at: int) -> dict:
    short = size(document(at))
    estimate = max(0, math.ceil((LEDGER_BYTES - short) / TASKS / (len(" ".join(WORDS)) / len(WORDS) + 1)))
    for words in range(estimate, estimate + 1000, 10):
        if size(doc := document(at, text(words))) >= LEDGER_BYTES:
            return doc
    raise ValueError(f"no padding within a thousand words reaches {LEDGER_BYTES} bytes")


def store(folder: Path, doc: dict) -> str:
    repository = SQLiteLedgerRepository(folder / DATABASE)
    repository.import_document(SLUG, doc)
    return repository.token(SLUG)


def p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def p95_or_none(samples: list[float]) -> float | None:
    return p95(samples) if samples else None


def cpu_seconds(pid: int) -> float:
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def server_resources(pid: int) -> tuple[int, int]:
    fields = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines())
    return int(fields["Threads"]), int(fields["VmRSS"].split()[0])


def resource_verdict(samples: list[tuple[float, int, int]]) -> list[str]:
    if not samples:
        return [f"server resource sampling did not cover {RESOURCE_WINDOW_S}s after warmup"]
    warmed = [sample for sample in samples if sample[0] >= samples[0][0] + RESOURCE_WARMUP_S]
    if len(warmed) < 3 or warmed[-1][0] - warmed[0][0] < RESOURCE_WINDOW_S:
        return [f"server resource sampling did not cover {RESOURCE_WINDOW_S}s after warmup"]
    width = (warmed[-1][0] - warmed[0][0]) / 3
    windows = [[sample for sample in warmed if min(int((sample[0] - warmed[0][0]) / width), 2) == n] for n in range(3)]
    if not all(windows):
        return ["server resource sampling missed a growth window"]
    problems = []
    for index, name, limit in ((1, "threads", THREAD_GROWTH), (2, "RSS", RSS_GROWTH_KIB)):
        first, middle, last = [statistics.median(sample[index] for sample in window) for window in windows]
        if first < middle < last and last - first > limit:
            problems.append(
                f"server {name} kept growing: medians {first:g}, {middle:g}, {last:g}; growth budget {limit}"
            )
    return problems


def write_every() -> float:
    """Each client's seconds between writes: all clients together write HEADROOM times the live peak minute."""
    return CLIENTS * 60 / (LIVE_PEAK_WRITES_PER_MINUTE * HEADROOM)


def sweeper() -> types.ModuleType:
    """The module whose loop sweeps the bin and expires alerts: the ledger API service, or the ledger server of a
    revision from before the ledger write cutover."""
    return api_service or ledger_server


def duration() -> float:
    owner = sweeper()
    loop = owner.upkeep if api_service else owner.watch_ledgers
    interval = inspect.signature(loop).parameters["interval"].default
    return (SWEEPS + 1) * owner.BIN_SWEEP_EVERY * interval


def busiest_window(samples: list[tuple[float, float]]) -> float | None:
    windows = []
    for start, cpu in samples:
        later = [(at, used) for at, used in samples if at - start >= CPU_WINDOW_S]
        if later:
            at, used = later[0]
            windows.append((used - cpu) / (at - start))
    return max(windows, default=None)


def paired_cores(samples: list[tuple[float, list[float]]], servers: int) -> dict[str, float | None]:
    """The busiest CPU window of the process taking writes, which the paired grade compares with the base, and on a
    revision with the ledger API service the read only ledger server's own window, which it does not."""
    series = {"busiest_cores": [(at, used[0]) for at, used in samples]}
    if servers > 1:
        series["read_busiest_cores"] = [(at, used[1]) for at, used in samples]
    return {key: None if (cores := busiest_window(part)) is None else round(cores, 3) for key, part in series.items()}


def requests_served(results: dict) -> int:
    """Requests the clients completed: each write's guard read and post, the two reads after it, and every single
    resource read."""
    return 2 * len(results["writes"]) + 2 * len(results["reads"]) + len(results["item_reads"])


def cpu_ms_per_request(samples: list[tuple[float, list[float]]], requests: int) -> float | None:
    """CPU milliseconds all ledger server processes spent per completed request over the load: the work each request
    costs, which a busy runner delays but does not inflate the way it caps a busiest window."""
    if len(samples) < 2 or not requests:
        return None
    return round(1000 * (sum(samples[-1][1]) - sum(samples[0][1])) / requests, 3)


def verdict(
    writes: list[float],
    expected: int,
    cores: float | None,
    errors: list[str],
    read_cores: float | None = None,
    servers: int = 1,
) -> list[str]:
    problems = [f"{len(errors)} requests failed, first: {errors[0]}"] if errors else []
    if len(writes) < MIN_WRITES * expected:
        problems.append(f"{len(writes)} writes completed of {expected} expected")
    if writes and (worst := p95(writes)) > WRITE_P95_S:
        problems.append(f"{WRITE_BREACH} {worst:.3f}s exceeds {WRITE_P95_S}s")
    measurements = [("server", cores, CPU_CORES)]
    if servers > 1:
        measurements.append(("read server", read_cores, math.inf if PAIRED_READ else READ_CPU_CORES))
    for name, used, limit in measurements:
        if used is None:
            problems.append(f"no {CPU_WINDOW_S}s window of {name} CPU was sampled")
        elif used > limit:
            problems.append(f"{name} CPU held {used:.2f} cores over {CPU_WINDOW_S}s, budget {limit}")
    return problems


def breaches(problems: list[str]) -> list[str]:
    """The problems an absolute budget names, write p95 and server CPU; every other problem is a fault of the code
    under load."""
    return [problem for problem in problems if problem.startswith(WRITE_BREACH) or " CPU held " in problem]


def unexpired(folder: Path, at: int) -> list[str]:
    """Alerts past their quiet hour that the expiry sweep should have closed during the load."""
    doc = SQLiteLedgerRepository(folder / DATABASE).export_document(SLUG)
    alerts = sweeper().ledger_alerts
    return [alert["id"] for alert in doc.get("alerts", []) if alerts.expired(alert, at)]


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def start_server(
    folder: Path,
    port: int,
    log: TextIO,
    argv: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
    cwd: str | None = None,
) -> subprocess.Popen:
    env = {
        **os.environ,
        "LEDGER_DIR": str(folder),
        "LEDGER_PORT": str(port),
        "SWARM_RELOAD": "0",
        "CONDITIONS_TRUSTED_OWNERS": "The-Cloud-Clockwork",
        **(extra_env or {}),
    }
    server = subprocess.Popen(
        argv or [sys.executable, ledger_server.__file__, "--serve"],
        cwd=cwd,
        env=env,
        stdout=log,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
    )
    startup_stderr: collections.deque[bytes] = collections.deque(maxlen=STDERR_TAIL_LINES)
    relay = threading.Thread(target=relay_stderr, args=(server.stderr, log.fileno(), startup_stderr), daemon=True)
    relay.start()
    RELAYS[server.pid] = relay
    deadline = time.monotonic() + SERVER_WAIT_S
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise SystemExit(
                startup_failure(server, startup_stderr, f"exited with {server.returncode} before listening")
            )
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return server
        except OSError:
            time.sleep(0.2)
    server.kill()
    server.wait()
    raise SystemExit(startup_failure(server, startup_stderr, f"did not listen on port {port} within {SERVER_WAIT_S}s"))


def startup_failure(server: subprocess.Popen, startup_stderr: collections.deque[bytes], outcome: str) -> str:
    RELAYS.pop(server.pid).join()
    return f"ledger server {outcome}; its stderr:\n" + b"".join(startup_stderr).decode(errors="replace")


def relay_stderr(pipe: BinaryIO, fd: int, tail: collections.deque[bytes]) -> None:
    for line in pipe:
        tail.append(line)
        view = memoryview(line)
        try:
            while view:
                view = view[os.write(fd, view) :]
        except OSError:
            pass


def stop_server(server: subprocess.Popen) -> None:
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()
    if relay := RELAYS.pop(server.pid, None):
        relay.join()


def start_servers(
    folder: Path, write_port: int, read_port: int, log: TextIO, read_log: TextIO
) -> list[subprocess.Popen]:
    """The ledger API service taking writes, then the read only ledger server taking reads; on a revision from
    before the ledger write cutover, the one ledger server that takes both."""
    if api_service is None:
        return [start_server(folder, write_port, log)]
    api = start_server(
        folder,
        write_port,
        log,
        argv=[sys.executable, "-m", "scripts.swarm_ledger.api_service", "--serve"],
        extra_env={"LEDGER_API_HOST": "127.0.0.1", "LEDGER_API_PORT": str(write_port)},
        cwd=str(ROOT),
    )
    try:
        return [api, start_server(folder, read_port, read_log)]
    except BaseException:
        stop_server(api)
        raise


def client(
    writer: ResourceClient, reader: ResourceClient, name: str, item: str, start: float, deadline: float, results: dict
) -> None:
    for n in itertools.count():
        began = start + n * write_every()
        if began >= deadline:
            return
        time.sleep(max(0.0, began - time.monotonic()))
        op = {"op": "add", "thread": f"{item}/comments", "id": f"c-{uuid.uuid4().hex[:10]}", "by": name}
        try:
            sent = time.monotonic()
            reply = writer.mutate(SLUG, [{**op, "text": f"Load check write {n} landed."}])
            if rejected := (reply.get("data") or reply).get("rejected"):
                raise ValueError(f"write rejected: {rejected}")
            results["writes"].append(time.monotonic() - sent)
            read = time.monotonic()
            reader.request(SLUG, item)
            reader.request(SLUG, "tasks?limit=100")
            results["reads"].append(time.monotonic() - read)
        except Exception as exc:  # every failure is a red request, whatever raised it
            results["errors"].append(f"{name}: {type(exc).__name__}: {exc}")


def reader(api: ResourceClient, items: list[str], start: float, deadline: float, results: dict) -> None:
    """One agent polling its own task, phase and follow up, READS_PER_SECOND single resource reads a second."""
    for n in itertools.count():
        began = start + n / READS_PER_SECOND
        if began >= deadline:
            return
        time.sleep(max(0.0, began - time.monotonic()))
        try:
            sent = time.monotonic()
            api.request(SLUG, items[n % len(items)])
            results["item_reads"].append(time.monotonic() - sent)
        except Exception as exc:  # every failure is a red request, whatever raised it
            results["errors"].append(f"{items[0]} reader: {type(exc).__name__}: {exc}")


def single_items(n: int) -> list[str]:
    return [f"tasks/t{n * (TASKS // CLIENTS)}", f"phases/p{n % PHASES}", f"followups/f-{n}"]


def watcher(base: str, credentials: dict, deadline: float, results: dict) -> None:
    """The operator's page: one event stream held open through the load, as the live page holds it."""
    request = urllib.request.Request(
        f"{base}/api/v1/ledgers/{SLUG}/events", headers={**credentials, "Accept": "text/event-stream"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as stream:
            while (remaining := deadline - time.monotonic()) > 0:
                stream.fp.raw._sock.settimeout(min(TIMEOUT_S, remaining))
                try:
                    chunk = stream.read1(65536)
                except TimeoutError:
                    if remaining <= TIMEOUT_S:
                        break
                    raise
                if not chunk and time.monotonic() < deadline:
                    raise ConnectionError("the server closed the stream before the load ended")
    except Exception as exc:  # a dropped or silent stream is a red request
        results["errors"].append(f"event stream: {type(exc).__name__}: {exc}")


def sample_cpu(pids: list[int], deadline: float, results: dict) -> None:
    """Each second until the deadline, the CPU seconds of each ledger server process and their sum, and the threads
    and RSS of every ledger server process, summed."""
    try:
        while True:
            at = time.monotonic()
            used = [cpu_seconds(pid) for pid in pids]
            results["cpu"].append((at, sum(used)))
            results["server_cpu"].append((at, used))
            threads, rss = zip(*(server_resources(pid) for pid in pids))
            results["resources"].append((at, sum(threads), sum(rss)))
            if at >= deadline:
                break
            time.sleep(1)
    except Exception as exc:
        results["errors"].append(f"server sampler: {type(exc).__name__}: {exc}")


def preflight(api: ResourceClient, name: str, item: str) -> None:
    op = {"op": "add", "thread": f"{item}/comments", "id": f"c-{uuid.uuid4().hex[:10]}", "by": name}
    try:
        reply = api.mutate(SLUG, [{**op, "text": "Load check write preflight landed."}])
    except urllib.error.HTTPError as exc:
        raise SystemExit(
            f"write preflight refused: HTTP {exc.code} {exc.reason}: {exc.read().decode(errors='replace')}"
        )
    except Exception as exc:  # any refusal fails the gate before the timed window
        raise SystemExit(f"write preflight refused: {type(exc).__name__}: {exc}")
    if rejected := (reply.get("data") or reply).get("rejected"):
        raise SystemExit(f"write preflight refused: write rejected: {rejected}")


class Front(ResourceClient):
    """One load client's writer, routed as the ledger front routes requests: every GET, the guard revision read of
    each write included, to the read only ledger server, and every POST to the ledger API service."""

    def __init__(self, write_base: str, read_base: str, credentials: dict[str, str]) -> None:
        super().__init__(write_base, credentials, TIMEOUT_S)
        self.read = ResourceClient(read_base, credentials, TIMEOUT_S)

    def request(self, slug: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            if payload is None:
                return self.read.request(slug, path)
            return super().request(slug, path, payload)
        except urllib.error.HTTPError as exc:
            method = "GET" if payload is None else "POST"
            address = exc.url.partition("?")[0]
            print(f"load request {method} {address} failed: HTTP {exc.code}", file=sys.stderr, flush=True)
            raise


def request_metrics(port: int, token: str) -> dict[str, Any]:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/metrics", headers={"X-Ledger-Token": token})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        return {}


def load(write_port: int, read_port: int, token: str, pids: list[int], seconds: float) -> dict:
    write_base, read_base = f"http://127.0.0.1:{write_port}", f"http://127.0.0.1:{read_port}"
    results = {"writes": [], "reads": [], "item_reads": [], "errors": [], "cpu": [], "server_cpu": [], "resources": []}
    apis = []
    for n in range(CLIENTS):
        name = f"ci@ab0000-{n:04d}"
        credentials = {"X-Ledger-Token": authority.agent_token(token, SLUG, name), "X-Ledger-Agent": name}
        writer = Front(write_base, read_base, credentials)
        writer.mutate(SLUG, [{"op": "join", "id": f"join-{uuid.uuid4().hex[:10]}", "by": name, "role": "member"}])
        apis.append((writer, writer.read, name, f"tasks/t{n * (TASKS // CLIENTS)}"))
    preflight(apis[0][0], apis[0][2], apis[0][3])
    began = time.monotonic()
    deadline = began + seconds
    threads = [
        threading.Thread(target=client, args=(*entry, began + n * write_every() / CLIENTS, deadline, results))
        for n, entry in enumerate(apis)
    ]
    threads += [
        threading.Thread(
            target=reader,
            args=(reader_client, single_items(n), began + n / CLIENTS / READS_PER_SECOND, deadline, results),
        )
        for n, (_, reader_client, _, _) in enumerate(apis)
    ]
    threads.append(threading.Thread(target=watcher, args=(read_base, {"X-Ledger-Token": token}, deadline, results)))
    threads.append(threading.Thread(target=sample_cpu, args=(pids, deadline, results)))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return {
        **results,
        "request_metrics": {
            "writer": request_metrics(write_port, token),
            "reader": request_metrics(read_port, token),
        },
    }


def run(folder: Path) -> tuple[list[str], float | None]:
    doc = full_size(core.now_ms())
    token = store(folder, doc)
    print(f"ledger {SLUG}: {len(doc['tasks'])} tasks, {size(doc)} bytes", flush=True)
    write_port = free_port()
    read_port = free_port() if api_service else write_port
    seconds = duration()
    log_path, read_log_path = folder / "server.log", folder / "server-read.log"
    with log_path.open("w") as log, read_log_path.open("w") as read_log:
        servers = start_servers(folder, write_port, read_port, log, read_log)
        try:
            results = load(write_port, read_port, token, [server.pid for server in servers], seconds)
        finally:
            for server in reversed(servers):
                stop_server(server)
    writes = results["writes"]
    cores = busiest_window([(at, used[0]) for at, used in results["server_cpu"]])
    read_cores = busiest_window([(at, used[1]) for at, used in results["server_cpu"]]) if len(servers) > 1 else None
    expected = CLIENTS * math.ceil(seconds / write_every())
    problems = verdict(writes, expected, cores, results["errors"], read_cores, len(servers))
    problems.extend(resource_verdict(results["resources"]))
    item_reads, expected_reads = results["item_reads"], CLIENTS * math.ceil(seconds * READS_PER_SECOND)
    if len(item_reads) < MIN_WRITES * expected_reads:
        problems.append(f"{len(item_reads)} single resource reads completed of {expected_reads} expected")
    if "Exception in thread" in (server_log := log_path.read_text() + read_log_path.read_text()):
        problems.append("a ledger server background thread died")
    if stale := unexpired(folder, core.now_ms()):
        problems.append(f"the expiry sweep left {len(stale)} alerts past their quiet hour open")
    print(
        json.dumps(
            {
                "seconds": seconds,
                "clients": CLIENTS,
                "write_every_s": round(write_every(), 3),
                "writes": len(writes),
                "write_p50_s": round(sorted(writes)[len(writes) // 2], 3) if writes else None,
                "write_p95_s": round(p95(writes), 3) if writes else None,
                "write_max_s": round(max(writes), 3) if writes else None,
                "reads": len(results["reads"]),
                "read_p95_s": round(p95(results["reads"]), 3) if results["reads"] else None,
                "item_reads": len(item_reads),
                "item_read_p95_s": round(p95(item_reads), 3) if item_reads else None,
                **paired_cores(results["server_cpu"], len(servers)),
                "requests": requests_served(results),
                "cpu_ms_per_request": cpu_ms_per_request(results["server_cpu"], requests_served(results)),
                "errors": len(results["errors"]),
                "problems": problems,
                "breaches": breaches(problems),
                "resources": results["resources"],
                "request_metrics": results.get("request_metrics", {}),
                "budget": {
                    "write_p95_s": WRITE_P95_S,
                    "cores": CPU_CORES,
                    "read_cores": READ_CPU_CORES,
                    "thread_growth": THREAD_GROWTH,
                    "rss_growth_kib": RSS_GROWTH_KIB,
                },
            }
        ),
        flush=True,
    )
    if problems:
        print(server_log[-4000:])
    return problems, p95_or_none(writes)


def measured(folder: Path) -> list[str]:
    problems, first = run(folder)
    if not problems or not all(problem.startswith(WRITE_BREACH) for problem in problems):
        return problems
    print(
        "::notice::write p95 alone broke its budget, so the gate repeated the measure once on a fresh ledger"
        " and graded the repeat, which passes only when the better of the two is within budget",
        flush=True,
    )
    repeat_problems, repeat = run(folder / "repeat")
    shown = "no writes" if repeat is None else f"{repeat:.3f}s"
    print(f"::notice::write p95 first {first:.3f}s, repeat {shown}, budget {WRITE_P95_S}s", flush=True)
    return repeat_problems


def budgets(source: str) -> dict:
    assigned = {
        node.targets[0].id: node.value
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
    }
    table = assigned.get("BUDGETS")
    if (
        not isinstance(table, ast.Dict)
        or None in table.keys
        or not all(isinstance(pick, ast.Name) for pick in table.values)
    ):
        sys.exit("the base gate names no BUDGETS table of min or max picks")
    picks = {ast.literal_eval(key): pick.id for key, pick in zip(table.keys, table.values)}
    if loosened := sorted(
        name for name, pick in picks.items() if name not in BUDGETS or BUDGETS[name].__name__ != pick
    ):
        sys.exit(f"the head drops or flips the base budget pick of {', '.join(loosened)}")
    found = {name: ast.literal_eval(value) for name, value in assigned.items() if name in BUDGETS}
    found.setdefault("READ_CPU_CORES", 1.0)
    legacy = {"RESOURCE_WARMUP_S": 20, "RESOURCE_WINDOW_S": 60, "THREAD_GROWTH": 8, "RSS_GROWTH_KIB": 65_536}
    if not set(legacy).intersection(found):
        found.update(legacy)
    if missing := sorted(set(BUDGETS) - set(found)):
        sys.exit(f"the base gate assigns no {', '.join(missing)}")
    return found


def base_budgets(revision: str) -> dict:
    gate = Path(__file__)
    # Repository relative, so a mutation sandbox copy inside the checkout still reads the tracked gate.
    show = subprocess.run(
        ["git", "show", f"{revision}:tests/ledger_load/{gate.name}"], cwd=gate.parent, capture_output=True, text=True
    )
    if show.returncode:
        sys.exit(f"git could not show the ledger load gate at base {revision}: {show.stderr.strip()}")
    return budgets(show.stdout)


def graded(base: dict) -> dict:
    return {name: pick(globals()[name], base[name]) for name, pick in BUDGETS.items()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True, help="an empty scratch ledger folder")
    parser.add_argument("--base", required=True, help="the revision whose budgets grade this run")
    parser.add_argument(
        "--paired", action="store_true", help="leave the read server CPU budget to the paired grade beside the base"
    )
    args = parser.parse_args(argv)
    if os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("the ledger load gate runs in CI only: it loads the machine for a minute and a half")
    globals().update(graded(base_budgets(args.base)), PAIRED_READ=args.paired)
    args.folder.mkdir(parents=True, exist_ok=True)
    problems = measured(args.folder)
    for problem in problems:
        print(f"::error::{problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
