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
    source = folder / "transcript.jsonl"
    transcript(source, target, 128)
    session = f"trace-{target}"
    events = (
        ["SessionStart", "UserPromptSubmit"]
        + [event for _ in range(TOOLS) for event in ("PreToolUse", "PostToolUse")]
        + ["Stop", "SessionEnd"]
    )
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


def drain() -> list[dict[str, Any]]:
    rows = []
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            pid, status, usage = os.wait4(-1, os.WNOHANG)
        except ChildProcessError:
            return rows
        if pid:
            rows.append(
                {
                    "pid": pid,
                    "exit_code": os.waitstatus_to_exitcode(status),
                    "cpu_seconds": usage.ru_utime + usage.ru_stime,
                }
            )
        else:
            time.sleep(0.02)
    raise TimeoutError("Detached proof children exceeded their drain bound")


def session(folder: Path, target: str) -> None:
    assert ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) == 0
    started = time.perf_counter()
    try:
        result = subprocess.run(
            [sys.executable, "-m", "tests.performance.trace_cost_probe", "actor", str(folder), target],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        detached = drain()
        assert result.returncode == 0, result.stderr[-3000:]
        rows = json.loads((folder / "events.json").read_text())
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        whole = usage.ru_utime + usage.ru_stime
        hook_cpu = sum(row["cpu_seconds"] for row in rows)
        detached_cpu = sum(row["cpu_seconds"] for row in detached)
        report = {
            "target": target,
            "tools": TOOLS,
            "events": rows,
            "exit_code": result.returncode,
            "whole_cpu": whole,
            "hook_cpu": hook_cpu,
            "detached_cpu": detached_cpu,
            "driver_cpu": whole - hook_cpu - detached_cpu,
            "detached_count": len(detached),
            "detached": detached,
            "wall_seconds": time.perf_counter() - started,
            "tool_pair_cpu": sum(row["cpu_seconds"] for row in rows if row["event"] in ("PreToolUse", "PostToolUse"))
            / TOOLS,
        }
        (folder / "session.json").write_text(json.dumps(report))
    finally:
        stop_children()


def replay(folder: Path) -> dict[str, Any]:
    from tests.performance.trace_upload_probe import uploads

    folder.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}"
    sessions = []
    try:
        for target in ("claude", "codex"):
            for enabled in (False, True):
                case = folder.parent.parent / f"trace-session-{target}-{enabled}"
                env = trace_environment(case / "home", target, endpoint if enabled else "")
                case.mkdir(parents=True, exist_ok=True)
                before = Sink.uploads
                call = [sys.executable, "-m", "tests.performance.trace_cost_probe", "session", str(case), target]
                result = subprocess.run(
                    call, cwd=ROOT, env=env, text=True, capture_output=True, timeout=220, check=False
                )
                assert result.returncode == 0, result.stderr[-4000:]
                row = json.loads((case / "session.json").read_text())
                row.update(trace_enabled=enabled, uploads=Sink.uploads - before)
                sessions.append(row)
        uploader = uploads(folder, endpoint)
        report = {
            "sessions": sessions,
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
        thread.join(5)


def table(report: dict[str, Any], folder: Path) -> None:
    lines = [
        "# Complete action CPU including detached trace workers",
        "",
        "Controlled coherent sessions: start, prompt, five before and after tool pairs, stop and end. "
        "A Linux child subreaper counts the session owner and every adopted detached subtree once. "
        "CPU includes all waited descendants; the loopback collector CPU is excluded. "
        "No workstation sample is added. No direct uploader request occurs in the tool events.",
        "",
        "| Harness | Trace enabled | Tool pair CPU | All hook CPU/action | Detached CPU/action | Driver CPU/action | Whole CPU/action | Session wall | Uploads |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report["sessions"]:
        values = [
            row["tool_pair_cpu"],
            *(row[key] / row["tools"] for key in ("hook_cpu", "detached_cpu", "driver_cpu", "whole_cpu")),
            row["wall_seconds"],
        ]
        lines.append(
            f"| {row['target']} | {row['trace_enabled']} | "
            + " | ".join(f"{v:.6f}" for v in values)
            + f" | {row['uploads']} |"
        )
    lines += [
        "",
        "| Harness | Source turns | Worker mode | Stage | CPU s | Wall s | Exit | Accepted bytes | Deferred |",
        "|---|---:|---|---|---:|---:|---:|---:|---|",
    ]
    for row in report["uploader"]:
        lines.append(
            f"| {row['target']} | {row['turns']} | {row['mode']} | {row['stage']} | {row['cpu_seconds']:.6f} | {row['wall_seconds']:.6f} | {row['exit_code']} | {row['accepted_bytes']} | {row['deferred']} |"
        )
    lines += [
        "",
        "Resident mode is a diagnostic counterfactual for reusing worker setup, not a production change. "
        "The default attempt deadline stays in force. Repeat stages with backlog are not no-change fast path measurements. "
        "The raw report retains CPU attribution for the instrumented uploader pass.",
    ]
    (folder / "table.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    {"actor": actor, "session": session}[sys.argv[1]](Path(sys.argv[2]), sys.argv[3])
