from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import defaultdict
from contextvars import ContextVar
from pathlib import Path
from types import FrameType
from typing import Any

REQUEST: ContextVar[tuple[str, str]] = ContextVar("cpu_request", default=("background", ""))
ROOT = Path(__file__).resolve().parents[1]


class CpuLedger:
    def __init__(self) -> None:
        self.rows: dict[tuple[int, str, str, str, str], float] = defaultdict(float)

    def add(self, thread: int, name: str, work: str, session: str, function: str, seconds: float) -> None:
        self.rows[thread, name, work, session, function] += seconds

    def report(self) -> list[dict[str, Any]]:
        return [
            dict(thread=key[0], name=key[1], work=key[2], session=key[3], function=key[4], cpu_s=seconds)
            for key, seconds in sorted(self.rows.items(), key=lambda row: row[1], reverse=True)
        ]


def _work(frame: FrameType | None, method: str) -> str:
    if method:
        return f"request:{method}"
    while frame:
        file = frame.f_code.co_filename.replace("\\", "/")
        name = frame.f_code.co_name
        if "/scheduler/" in file:
            return f"scheduler:{name}"
        if "/watchfiles/" in file:
            return "source_poll"
        if file.endswith("mcp_serving/lifespan.py") and name.startswith("_watch"):
            return "source_membership_poll"
        if file.endswith("mcp_serving/watch.py") and name == "_watch":
            return "content_timer"
        if file.endswith("mcp/_library.py"):
            return f"library:{name}"
        frame = frame.f_back
    return "runtime_or_unclassified"


class Profile:
    def __init__(self) -> None:
        self.ledger = CpuLedger()
        self.previous: dict[int, float] = {}
        self.names: dict[int, str] = {}
        self.events = 0
        self.active = True

    def event(self, frame: FrameType, event: str, arg: Any) -> None:
        if not self.active or event != "call":
            return
        now = time.thread_time()
        tid = threading.get_native_id()
        previous = self.previous.get(tid)
        self.events += 1
        if previous is not None and now - previous < 0.01:
            return
        session, method = REQUEST.get()
        if previous is not None:
            function = f"{frame.f_code.co_filename}:{frame.f_code.co_firstlineno}:{frame.f_code.co_name}"
            self.ledger.add(
                tid, self.names.get(tid, "new-thread"), _work(frame, method), session, function, now - previous
            )
        self.previous[tid] = time.thread_time()


def _threads() -> list[dict[str, Any]]:
    names = {thread.native_id: thread.name for thread in threading.enumerate()}
    rows = []
    ticks = os.sysconf("SC_CLK_TCK")
    for folder in Path("/proc/self/task").iterdir():
        try:
            fields = (folder / "stat").read_text().rsplit(")", 1)[1].split()
            rows.append(
                dict(
                    thread=int(folder.name),
                    name=names.get(int(folder.name), "native"),
                    cpu_s=(int(fields[11]) + int(fields[12])) / ticks,
                )
            )
        except FileNotFoundError:
            pass
    return rows


def _boundary() -> dict[str, Any]:
    from hooks.mcp._library import LIBRARY
    from scripts.mcp_serving import lifespan

    row: dict[str, Any] = dict(wall=time.monotonic(), cpu=time.process_time(), threads=_threads())
    members = lifespan._memberships()
    roots = lifespan._watch_paths(members)
    row["homes"] = [str(root) for root in LIBRARY.roots()]
    row["watch_roots"] = [str(root) for root in roots]
    return row


def _server(folder: Path, instrumented: bool) -> None:
    from fastmcp.server.dependencies import get_http_headers
    from fastmcp.server.middleware import Middleware

    import hooks.mcp as serving

    class NamedRequests(Middleware):
        async def on_request(self, context: Any, call_next: Any) -> Any:
            headers = get_http_headers()
            token = REQUEST.set((headers.get("x-agentihooks-session", "unknown"), context.method))
            try:
                return await call_next(context)
            finally:
                REQUEST.reset(token)

    import faulthandler

    faulthandler.dump_traceback_later(45, repeat=True)
    original = serving._ready

    def ready(transport: str) -> Any:
        instance = original(transport)
        instance.middleware.insert(0, NamedRequests())
        return instance

    serving._ready = ready
    profile = Profile()
    profile.active = False
    phases: list[dict[str, Any]] = []

    def boundary(signum: int, frame: FrameType | None) -> None:
        profile.active = False
        row = _boundary()
        row["attribution"] = profile.ledger.report() if instrumented else []
        row["profile_events"] = profile.events
        phases.append(row)
        (folder / "boundaries.json").write_text(json.dumps(phases))
        profile.ledger = CpuLedger()
        profile.previous.clear()
        profile.names = {row["thread"]: row["name"] for row in row["threads"]}
        profile.events = 0
        profile.active = instrumented and len(phases) < 3

    signal.signal(signal.SIGUSR1, boundary)
    if instrumented:
        threading.setprofile(profile.event)
        sys.setprofile(profile.event)
    try:
        serving.serve()
    finally:
        profile.active = False
        threading.setprofile(None)
        sys.setprofile(None)


def _environment(folder: Path) -> dict[str, str]:
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LD_LIBRARY_PATH") if key in os.environ}
    env |= {
        "HOME": str(folder),
        "XDG_CONFIG_HOME": str(folder / "config"),
        "XDG_STATE_HOME": str(folder / "state"),
        "GH_CONFIG_DIR": str(Path.home() / ".config/gh"),
        "AGENTIHOOKS_HOME": str(folder / "agentihooks"),
        "CLAUDE_CONFIG_DIR": str(folder / "home"),
        "CODEX_HOME": str(folder / "codex"),
        "COPILOT_HOME": str(folder / "copilot"),
        "BROADCAST_FILE": str(folder / "agentihooks/broadcast.json"),
        "MCP_TRANSPORT": "streamable-http",
        "MCP_HOST": "127.0.0.1",
        "FASTMCP_MCP_CAMELCASE_COMPAT": "false",
        "PYTHONUNBUFFERED": "1",
    }
    return env


async def _client(url: str, home: str, session: str, warm: bool) -> None:
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    headers = {"x-agentihooks-claude-config-dir": home, "x-agentihooks-session": session}
    async with Client(StreamableHttpTransport(url, headers=headers), cache=False) as client:
        if warm:
            reply = await client.call_tool("doctrine_read", {"id": "rule/probe"})
            assert not reply.is_error, reply
            return
        started = time.monotonic()
        for index in range(60):
            await asyncio.sleep(max(0, started + index - time.monotonic()))
            reply = await client.call_tool("doctrine_read", {"id": "rule/probe"})
            assert not reply.is_error, reply
    os.write(sys.stdout.fileno(), (json.dumps({"session": session, "calls": 60}) + "\n").encode())


def _client_run(url: str, home: str, session: str, warm: bool) -> None:
    asyncio.run(_client(url, home, session, warm))


def _end_batch(signum: int, frame: FrameType | None) -> None:
    raise SystemExit(128 + signum)


def _batch(url: str, homes: list[str], warm: bool) -> None:
    import importlib
    import multiprocessing

    importlib.import_module("fastmcp.client.transports")
    workers = []
    signal.signal(signal.SIGTERM, _end_batch)
    context = multiprocessing.get_context("fork")
    try:
        for index, home in enumerate(homes):
            worker = context.Process(target=_client_run, args=(url, home, f"session-{index}", warm))
            worker.start()
            workers.append(worker)
        for worker in workers:
            worker.join(timeout=90)
            assert worker.exitcode == 0, f"caller process exit {worker.exitcode}"
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.kill()
                worker.join(timeout=10)


def _until(predicate: Any, process: subprocess.Popen[Any], log: Path) -> None:
    deadline = time.monotonic() + 60
    while not predicate():
        assert process.poll() is None and time.monotonic() < deadline, log.read_text()
        time.sleep(0.02)


def _signal(process: subprocess.Popen[Any], folder: Path, count: int, log: Path) -> list[dict[str, Any]]:
    target = folder / "boundaries.json"
    process.send_signal(signal.SIGUSR1)

    def written() -> bool:
        try:
            return len(json.loads(target.read_text())) == count
        except (FileNotFoundError, json.JSONDecodeError):
            return False

    _until(written, process, log)
    return json.loads(target.read_text())


def _phase(start: dict[str, Any], end: dict[str, Any], name: str) -> dict[str, Any]:
    wall = end["wall"] - start["wall"]
    cpu = end["cpu"] - start["cpu"]
    before = {row["thread"]: row["cpu_s"] for row in start["threads"]}
    threads = [dict(row, cpu_s=row["cpu_s"] - before.get(row["thread"], 0)) for row in end["threads"]]
    for row in threads:
        row["core_percent"] = 100 * row["cpu_s"] / wall
        row["process_share_percent"] = 100 * row["cpu_s"] / cpu if cpu else 0
    attributed = sum(row["cpu_s"] for row in end["attribution"])
    return dict(
        phase=name,
        wall_s=wall,
        cpu_s=cpu,
        core_percent=100 * cpu / wall,
        threads=threads,
        exited_threads=sorted(set(before) - {row["thread"] for row in threads}),
        attribution=end["attribution"],
        attributed_cpu_s=attributed,
        unattributed_tail_cpu_s=cpu - attributed,
        native_thread_resolution_s=1 / os.sysconf("SC_CLK_TCK"),
        profile_events=end["profile_events"],
        sample_interval_cpu_s=0.01,
    )


def _stop(process: subprocess.Popen[Any]) -> None:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def _signal_group(process: subprocess.Popen[Any], signum: int) -> None:
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        return


def _stop_callers(process: subprocess.Popen[Any]) -> None:
    _signal_group(process, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        _signal_group(process, signal.SIGKILL)
        process.wait(timeout=10)
    finally:
        _signal_group(process, signal.SIGKILL)


def _callers(command: list[str], env: dict[str, str], seconds: int) -> str:
    process = subprocess.Popen(
        command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
    )
    try:
        out, err = process.communicate(timeout=seconds)
        assert process.returncode == 0, err
        return out
    finally:
        _stop_callers(process)


def _run(folder: Path, instrumented: bool) -> dict[str, Any]:
    from tests.mcp_homes import write_home

    folder.mkdir()
    homes = [
        write_home(folder / f"caller-{index}", {"rule/probe": "Synthetic CPU measurement rule."}) for index in range(10)
    ]
    write_home(folder / "home", {"rule/probe": "Synthetic CPU measurement rule."})
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = _environment(folder)
    env["MCP_PORT"] = str(port)
    log = folder / "server.log"
    with log.open("w") as output:
        process = subprocess.Popen(
            [sys.executable, "-m", "tests.mcp_cpu_profile", "server", str(folder), str(int(instrumented))],
            cwd=ROOT,
            env=env,
            stdout=output,
            stderr=output,
            start_new_session=True,
        )
    url = f"http://127.0.0.1:{port}/mcp"

    def listening() -> bool:
        with socket.socket() as probe:
            return probe.connect_ex(("127.0.0.1", port)) == 0

    try:
        _until(listening, process, log)
        command = [
            sys.executable,
            "-m",
            "tests.mcp_cpu_profile",
            "batch",
            url,
            json.dumps([str(home) for home in homes]),
        ]
        _callers(command + ["warm"], env, 30)
        _signal(process, folder, 1, log)
        time.sleep(60)
        _signal(process, folder, 2, log)
        load_start = time.monotonic()
        out = _callers(command + ["load"], env, 90)
        calls = {row["session"]: row["calls"] for row in map(json.loads, out.splitlines())}
        time.sleep(max(0, 60 - (time.monotonic() - load_start)))
        boundaries = _signal(process, folder, 3, log)
        return dict(
            instrumented=instrumented,
            calls=calls,
            phases=[_phase(boundaries[0], boundaries[1], "idle"), _phase(boundaries[1], boundaries[2], "ten_sessions")],
            boundaries=boundaries,
        )
    finally:
        _stop(process)


def _totals(phase: dict[str, Any], dimension: str) -> list[dict[str, Any]]:
    totals: dict[str, float] = defaultdict(float)
    for row in phase["attribution"]:
        totals[str(row[dimension])] += row["cpu_s"]
    return [
        dict(name=name, cpu_s=cpu, process_share_percent=100 * cpu / phase["cpu_s"] if phase["cpu_s"] else 0)
        for name, cpu in sorted(totals.items(), key=lambda row: row[1], reverse=True)
    ]


def _summary(report: dict[str, Any]) -> str:
    lines = [
        "# Tool server CPU measured in GitHub",
        "",
        "CPU percentages use one core. Work and session shares are sampled estimates tagged at the next Python call after ten milliseconds of thread CPU. Dimensions overlap and must not be added together.",
        "",
        "| Instrumented | Phase | Wall seconds | CPU seconds | Percent of core |",
        "|---|---|---:|---:|---:|",
    ]
    for run in report["runs"]:
        for phase in run["phases"]:
            lines.append(
                f"| {run['instrumented']} | {phase['phase']} | {phase['wall_s']:.3f} | {phase['cpu_s']:.6f} | {phase['core_percent']:.3f} |"
            )
    for phase in report["runs"][1]["phases"]:
        lines.extend(
            [
                "",
                f"## Profiled {phase['phase']}",
                "",
                "| Thread | Name | CPU seconds | Process share percent |",
                "|---|---|---:|---:|",
            ]
        )
        for row in phase["threads"]:
            lines.append(
                f"| {row['thread']} | {row['name']} | {row['cpu_s']:.6f} | {row['process_share_percent']:.3f} |"
            )
        for dimension in ("work", "session"):
            lines.extend(
                ["", f"### {dimension}", "", "| Name | CPU seconds | Process share percent |", "|---|---:|---:|"]
            )
            for row in _totals(phase, dimension):
                lines.append(f"| {row['name']} | {row['cpu_s']:.6f} | {row['process_share_percent']:.3f} |")
        lines.extend(
            [
                "",
                f"Unattributed tail and boundary capture: {phase['unattributed_tail_cpu_s']:.6f} CPU seconds.",
            ]
        )
    lines.extend(
        [
            "",
            "## Workstation comparison",
            "",
            "Supplied readings: 12.5 percent of one core over thirty seconds; 134 CPU seconds over 1069 seconds; sixteen threads; busiest accumulated 84 of 142 CPU seconds. These were different windows, not simultaneous observations.",
            "",
            "| Claim | Verdict |",
            "|---|---|",
        ]
    )
    lines.extend(f"| {claim} | {verdict} |" for claim, verdict in report["claims"].items())
    lines.extend(["", "## Limits", "", *[f"- {limit}" for limit in report["limitations"]]])
    return "\n".join(lines) + "\n"


def measure(folder: Path) -> dict[str, Any]:
    import importlib.metadata
    import platform

    destination = Path(os.environ["PROOF_REPORT_DIR"]) / "mcp-cpu"
    destination.mkdir(parents=True, exist_ok=True)
    runs = [_run(destination / "unprofiled", False), _run(destination / "profiled", True)]
    overhead = [
        dict(
            phase=plain["phase"],
            observed_extra_cpu_s=profiled["cpu_s"] - plain["cpu_s"],
            observed_extra_core_percent=profiled["core_percent"] - plain["core_percent"],
        )
        for plain, profiled in zip(runs[0]["phases"], runs[1]["phases"], strict=True)
    ]
    report = dict(
        clients=10,
        runs=runs,
        overhead=overhead,
        packages={
            name: importlib.metadata.version(name) for name in ("fastmcp", "mcp", "watchfiles", "anyio", "uvicorn")
        },
        python=sys.version,
        platform=platform.platform(),
        runner=os.environ.get("RUNNER_NAME", "unknown"),
        source=os.environ.get("GITHUB_SHA", "unknown"),
        workload="Ten distinct homes and caller processes forked after shared SDK imports, one doctrine_read per session per second for sixty calls. Warm all homes before idle. Fresh transports per phase; client CPU excluded.",
        claims={
            "Real production serving entry measured with isolated homes": "confirmed",
            "Ten callers each completed sixty successful rule requests per run": "confirmed",
            "Idle CPU alone explains the workstation reading": "unproven: different data, integrations, hardware and request mix",
            "Every native thread is assigned to Python work": "unproven: native-only and exited threads remain explicit gaps",
            "A behavior repair and its gain are justified": "unproven: diagnosis only; no repair measured",
        },
        limitations=[
            "Synthetic homes contain one rule each; workstation cardinality and request mix unknown.",
            "External bus, brain, telemetry and production scheduler configuration are absent from isolated environment.",
            "Work attribution samples ten millisecond thread CPU windows at Python calls; no waiting wall time is charged. Window tags are estimates and can cross work or caller boundaries. Classification callback CPU is excluded; fast callback overhead remains inside the sampled CPU and is exposed by matched totals.",
            "Boundary capture and serialization contribute to the process remainder; dimensions overlap and are not additive.",
            "Native threads without Python events remain unattributed; exited native threads may be absent from boundary counters.",
            "Profiled and unprofiled runs are sequential, not randomized; observed difference includes run variation.",
        ],
        workstation=dict(
            core_percent_30s=12.5,
            cpu_s_since_restart=134,
            uptime_s=1069,
            threads=16,
            busiest_cpu_s=84,
            process_cpu_s=142,
        ),
    )
    destination = Path(os.environ["PROOF_REPORT_DIR"]) / "mcp-cpu"
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "measurement.json").write_text(json.dumps(report, indent=2))
    (destination / "measurement.md").write_text(_summary(report))
    for mode in ("unprofiled", "profiled"):
        (destination / f"{mode}-server.log").write_bytes((destination / mode / "server.log").read_bytes())
    return report


if __name__ == "__main__":
    if sys.argv[1] == "server":
        _server(Path(sys.argv[2]), bool(int(sys.argv[3])))
    else:
        _batch(sys.argv[2], json.loads(sys.argv[3]), sys.argv[4] == "warm")
