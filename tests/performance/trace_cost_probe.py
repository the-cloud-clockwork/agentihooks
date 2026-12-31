import ctypes
import json
import os
import resource
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tests.performance.hook_cost_probe import ROOT, environment

TOOLS = 5
REQUEST_EVENTS = {
    "SessionStart": "start",
    "UserPromptSubmit": "prompt",
    "Stop": "stop",
    "SessionEnd": "end",
    "PreCompact": "compact",
}


class Sink(BaseHTTPRequestHandler):
    uploads = 0
    received_bytes = 0

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        Sink.uploads += 1
        Sink.received_bytes += length
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        return


def trace_environment(home: Path, target: str, endpoint: str) -> dict[str, str]:
    env = environment(home, target)
    if endpoint:
        env.update(
            {
                "OTEL_LANGFUSE_ENABLED": "true",
                "AGENTIHOOKS_LANGFUSE_ENABLED": "true",
                "OTEL_LANGFUSE_ENDPOINT": endpoint,
                "OTEL_LANGFUSE_PUBLIC_KEY": uuid.uuid4().hex,
                "OTEL_LANGFUSE_SECRET_KEY": uuid.uuid4().hex,
            }
        )
    return env


def add_turn(path: Path, target: str, index: int) -> None:
    stamp = datetime.fromtimestamp(1_790_000_000 + index, timezone.utc).isoformat()
    rows = []
    for role, text in (("user", f"Read synthetic status {index}"), ("assistant", "Synthetic result. " * 64)):
        message = {"role": role, "content": [{"type": "text", "text": text}]}
        if target == "codex":
            message.update(type="message", id=f"{role}-{index}")
            row = {"timestamp": stamp, "type": "response_item", "payload": message}
        else:
            message.update(id=f"{role}-{index}", model="synthetic", usage={"input_tokens": 10, "output_tokens": 20})
            row = {"timestamp": stamp, "type": role, "uuid": f"{role}-{index}", "message": message}
        rows.append(row)
    with path.open("a") as stream:
        stream.writelines(json.dumps(row) + "\n" for row in rows)


def transcript(path: Path, target: str, count: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    for index in range(count):
        add_turn(path, target, index)


def actor(folder: Path, target: str) -> None:
    (folder / "actor.json").write_text(json.dumps({"pid": os.getpid(), "parent": os.getppid()}))
    source = folder / "transcript.jsonl"
    transcript(source, target, 128)
    session = f"trace-{target}"
    events = (
        ["SessionStart", "UserPromptSubmit"]
        + [event for _ in range(TOOLS) for event in ("PreToolUse", "PostToolUse")]
        + ["Stop", "SessionEnd"]
    )
    if only := os.environ.get("TRACE_PROBE_ONLY_EVENT"):
        events = [only]
    rows = []
    for index, event in enumerate(events):
        if event == "PreToolUse":
            add_turn(source, target, 128 + index)
        payload = {
            "hook_event_name": event,
            "session_id": session,
            "cwd": str(folder),
            "transcript_path": str(source),
            "source": "startup",
            "reason": "other",
            "prompt": "Read synthetic status.",
            "tool_name": "shell" if target == "codex" else "Bash",
            "tool_input": {"command": "git status --short"},
            "tool_response": {"stdout": "", "exit_code": 0},
        }
        output = folder / f"event-{index}.json"
        call = [sys.executable, "-m", "tests.performance.hook_cost_probe", str(output), "0"]
        result = subprocess.run(
            call, cwd=ROOT, input=json.dumps(payload), text=True, capture_output=True, timeout=60, check=False
        )
        assert output.exists(), result.stderr[-2000:]
        row = json.loads(output.read_text())
        row.update(event=event, process_exit=result.returncode, trace_request=REQUEST_EVENTS.get(event))
        if result.returncode:
            row["diagnostic"] = result.stderr[-2000:]
        rows.append(row)
    (folder / "events.json").write_text(json.dumps(rows))


def process_role(pid: str) -> str:
    parts = (Path("/proc") / pid / "cmdline").read_bytes().split(b"\0")
    if b"-m" in parts:
        module = parts[parts.index(b"-m") + 1].decode(errors="replace")
        if module.startswith(("hooks.", "scripts.", "tests.")):
            return module
    if len(parts) > 3 and b"from hooks._async import run_job" in parts[2]:
        return parts[-2].decode(errors="replace")
    return "unclassified"


def monitor_children(done: threading.Event, roles: dict[int, str]) -> None:
    while not done.is_set():
        pending = [os.getpid()]
        seen: set[int] = set()
        while pending:
            parent = pending.pop()
            if parent in seen:
                continue
            seen.add(parent)
            try:
                children = Path(f"/proc/{parent}/task/{parent}/children").read_text().split()
            except OSError:
                continue
            for value in children:
                pending.append(int(value))
                try:
                    role = process_role(value)
                except (OSError, ValueError):
                    continue
                if role != "unclassified":
                    roles[int(value)] = role
        time.sleep(0.01)


def stop_children() -> None:
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        ids = children.read_text().split()
        if not ids:
            return
        for value in ids:
            try:
                os.kill(int(value), signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        time.sleep(0.01)


def child_snapshot(roles: dict[int, str]) -> list[dict[str, Any]]:
    result = []
    for value in Path(f"/proc/self/task/{os.getpid()}/children").read_text().split():
        try:
            fields = (Path("/proc") / value / "stat").read_text().rpartition(")")[2].split()
            cpu = (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
            result.append(
                {
                    "pid": int(value),
                    "role": roles.get(int(value), "unclassified"),
                    "state": fields[0],
                    "cpu_seconds": cpu,
                }
            )
        except (OSError, ValueError):
            continue
    return result


def owner_snapshot() -> list[dict[str, Any]]:
    result = []
    for path in Path(os.environ["AGENTIHOOKS_HOME"]).rglob("trace-*.json"):
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        row = {
            name: state[name]
            for name in ("owner_pid", "owner_start", "supervisor_pid", "supervisor_start")
            if isinstance(state.get(name), int)
        }
        row.update(file=path.name, pending_count=len(state.get("pending", [])), source=state.get("source", {}))
        result.append(row)
    return result


def stop_resident_mcp(roles: dict[int, str], stopped: dict[int, float]) -> None:
    children = set(Path(f"/proc/self/task/{os.getpid()}/children").read_text().split())
    for pid, role in roles.copy().items():
        if role != "hooks.mcp" or str(pid) not in children:
            continue
        try:
            if pid not in stopped:
                os.kill(pid, signal.SIGTERM)
                stopped[pid] = time.monotonic()
            elif time.monotonic() - stopped[pid] >= 15:
                os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            continue


def drain(roles: dict[int, str], folder: Path) -> list[dict[str, Any]]:
    rows = []
    stopped: dict[int, float] = {}
    deadline = time.monotonic() + (90 if os.environ.get("OTEL_LANGFUSE_ENABLED") == "true" else 45)
    while time.monotonic() < deadline:
        stop_resident_mcp(roles, stopped)
        try:
            pid, status, usage = os.wait4(-1, os.WNOHANG)
        except ChildProcessError:
            return rows
        if pid:
            rows.append(
                {
                    "pid": pid,
                    "role": roles.get(pid, "unclassified"),
                    "resident_fixture_shutdown": pid in stopped,
                    "exit_code": os.waitstatus_to_exitcode(status),
                    "cpu_seconds": usage.ru_utime + usage.ru_stime,
                }
            )
        else:
            time.sleep(0.02)
    packet = {
        "children": child_snapshot(roles),
        "owners": owner_snapshot(),
        "reaped": rows,
        "actor": json.loads((folder / "actor.json").read_text()),
    }
    (folder / "failure.json").write_text(json.dumps(packet))
    raise TimeoutError(json.dumps(packet))


def session(folder: Path, target: str) -> None:
    assert ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) == 0
    started = time.perf_counter()
    done = threading.Event()
    roles: dict[int, str] = {}
    watcher = threading.Thread(target=monitor_children, args=(done, roles), daemon=True)
    watcher.start()
    try:
        result = subprocess.run(
            [sys.executable, "-m", "tests.performance.trace_cost_probe", "actor", str(folder), target],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        detached = drain(roles, folder)
        assert result.returncode == 0, result.stderr[-3000:]
        rows = json.loads((folder / "events.json").read_text())
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        whole = usage.ru_utime + usage.ru_stime
        hook_cpu = sum(row["cpu_seconds"] for row in rows)
        detached_cpu = sum(row["cpu_seconds"] for row in detached)
        report = {
            "target": target,
            "tools": sum(row["event"] == "PreToolUse" for row in rows),
            "events": rows,
            "exit_code": result.returncode,
            "whole_cpu": whole,
            "hook_cpu": hook_cpu,
            "detached_cpu": detached_cpu,
            "mcp_resident_cpu": sum(row["cpu_seconds"] for row in detached if row.get("role") == "hooks.mcp"),
            "trace_cpu": sum(
                row["cpu_seconds"]
                for row in detached
                if row.get("role") in ("trace_flush", "trace_recovery", "hooks.observability.trace_flush")
            ),
            "trace_count": sum(row.get("role") in ("trace_flush", "trace_recovery") for row in detached),
            "observed_upload_attempts": sum(
                role == "hooks.observability.trace_flush" for role in roles.copy().values()
            ),
            "driver_cpu": whole - hook_cpu - detached_cpu,
            "detached_count": len(detached),
            "detached": detached,
            "wall_seconds": time.perf_counter() - started,
            "tool_pair_cpu": sum(row["cpu_seconds"] for row in rows if row["event"] in ("PreToolUse", "PostToolUse"))
            / max(1, sum(row["event"] == "PreToolUse" for row in rows)),
        }
        (folder / "session.json").write_text(json.dumps(report))
    finally:
        stop_children()
        done.set()
        watcher.join(15)


def session_case(folder: Path, target: str, endpoint: str, enabled: bool, only: str = "") -> dict[str, Any]:
    case = folder.parent.parent / f"trace-session-{target}-{enabled}-{only or 'all'}"
    env = trace_environment(case / "home", target, endpoint if enabled else "")
    if only:
        env["TRACE_PROBE_ONLY_EVENT"] = only
    case.mkdir(parents=True, exist_ok=True)
    before = Sink.uploads
    call = [sys.executable, "-m", "tests.performance.trace_cost_probe", "session", str(case), target]
    result = subprocess.run(call, cwd=ROOT, env=env, text=True, capture_output=True, timeout=220, check=False)
    if result.returncode:
        failed = case / "failure.json"
        content = failed.read_text() if failed.exists() else json.dumps({"stderr": result.stderr[-4000:]})
        (folder / f"failure-{target}-{enabled}-{only or 'all'}.json").write_text(content)
    assert result.returncode == 0, result.stderr[-4000:]
    row = json.loads((case / "session.json").read_text())
    row.update(trace_enabled=enabled, uploads=Sink.uploads - before, isolated_event=only)
    return row


def replay(folder: Path) -> dict[str, Any]:
    from tests.performance.trace_upload_probe import uploads

    folder.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
    server.daemon_threads = False
    server.block_on_close = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}"
    try:
        uploader = uploads(folder, endpoint)
        (folder / "uploader.json").write_text(json.dumps(uploader, sort_keys=True))
        sessions = [
            session_case(folder, target, endpoint, enabled)
            for target in ("claude", "codex")
            for enabled in (False, True)
        ]
        event_traces = [
            session_case(folder, target, endpoint, True, event)
            for target in ("claude", "codex")
            for event in REQUEST_EVENTS
        ]
        report = {
            "sessions": sessions,
            "event_traces": event_traces,
            "uploader": uploader,
            "source_commit": os.environ.get("GITHUB_SHA", "unknown"),
            "request_events": REQUEST_EVENTS,
        }
        (folder / "raw.json").write_text(json.dumps(report, sort_keys=True))
        table(report, folder)
        return report
    finally:
        server.shutdown()
        server.server_close()
        thread.join(15)


def event_table(lines: list[str], report: dict[str, Any]) -> None:
    lines += [
        "",
        "Isolated event owners exit after one event, so each row includes its final exporter drain.",
        "The coherent session table above measures coalesced requests across a realistic tool sequence.",
        "",
        "| Harness | Event | Hook CPU s | Trace CPU s | MCP CPU s | Other detached CPU s | Driver CPU s | Whole CPU s | Observed attempts | HTTP batches |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report["event_traces"]:
        values = [
            row["hook_cpu"],
            row["trace_cpu"],
            row["mcp_resident_cpu"],
            row["detached_cpu"] - row["trace_cpu"] - row["mcp_resident_cpu"],
            row["driver_cpu"],
            row["whole_cpu"],
        ]
        lines.append(
            f"| {row['target']} | {row['isolated_event']} | "
            + " | ".join(f"{v:.6f}" for v in values)
            + f" | {row['observed_upload_attempts']} | {row['uploads']} |"
        )


def table(report: dict[str, Any], folder: Path) -> None:
    lines = [
        "# Complete action CPU including detached trace workers",
        "",
        "Controlled coherent sessions: start, prompt, five before and after tool pairs, stop and end. "
        "A Linux child subreaper counts the session owner and every adopted detached subtree once. "
        "CPU includes all waited descendants; the loopback collector CPU is excluded. "
        "No workstation sample is added. No direct uploader request occurs in the tool events. "
        "Shared MCP startup and proof driver CPU are retained separately. "
        "Observed attempts are a polling lower bound and their CPU is already included in trace subtree CPU.",
        "",
        "| Harness | Trace enabled | Tool pair CPU | All hook CPU/action | Trace CPU/action | MCP CPU/action | Other detached CPU/action | Driver CPU/action | Whole CPU/action | Session wall | Observed attempts | HTTP batches |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report["sessions"]:
        other = row["detached_cpu"] - row["trace_cpu"] - row["mcp_resident_cpu"]
        values = [
            row["tool_pair_cpu"],
            *(row[key] / row["tools"] for key in ("hook_cpu", "trace_cpu", "mcp_resident_cpu")),
            other / row["tools"],
            row["driver_cpu"] / row["tools"],
            row["whole_cpu"] / row["tools"],
            row["wall_seconds"],
        ]
        lines.append(
            f"| {row['target']} | {row['trace_enabled']} | "
            + " | ".join(f"{v:.6f}" for v in values)
            + f" | {row['observed_upload_attempts']} | {row['uploads']} |"
        )
    lines += [
        "",
        "| Harness | Source turns | Worker mode | Stage | CPU s | Export path CPU s | Wall s | Exit | Source bytes | Accepted bytes | Deferred |",
        "|---|---:|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for row in report["uploader"]:
        lines.append(
            f"| {row['target']} | {row['turns']} | {row['mode']} | {row['stage']} | {row['cpu_seconds']:.6f} | {row['export_path_cpu']:.6f} | {row['wall_seconds']:.6f} | {row['exit_code']} | {row['source_bytes']} | {row['accepted_bytes']} | {row['deferred']} |"
        )
    lines += [
        "",
        "Resident mode is a diagnostic counterfactual for reusing worker setup, not a production change. "
        "The default attempt deadline stays in force. Repeat stages with backlog are not no-change fast path measurements. "
        "The raw report retains CPU attribution for the instrumented uploader pass.",
    ]
    event_table(lines, report)
    (folder / "table.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    {"actor": actor, "session": session}[sys.argv[1]](Path(sys.argv[2]), sys.argv[3])
