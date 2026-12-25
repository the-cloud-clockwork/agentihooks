"""Drain then restart.

A session launched by `agentihooks init-agent` that started before an install
affecting sessions (a plugin, an MCP registration) is restarted once its turn ends:
killed, then resumed with the same id, name, account and directory, once a dry run
of that resume passed. A seat of a ledger or quick swarm is skipped, since a restart
moves it off the process its seat is bound to; it picks up the change only when the
swarm starts its successor.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from hooks.lifecycle.guard import _home

LAUNCH_ENV = "AGENTIHOOKS_TERMINAL_LAUNCH"
NOTE = (
    "Resumed after a dependency or MCP change that needed a restart. "
    "If you use Serena, call activate_project with your worktree's absolute path again. "
    "Re-arm your Monitors, then continue where you stopped."
)


def latest_affecting_change(home: Path) -> float:
    try:
        lines = (home / "deps-installs.jsonl").read_text().splitlines()
    except OSError:
        return 0.0
    stamps = [0.0]
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("ok") and entry.get("affects_sessions"):
            stamps.append(float(entry.get("ts", 0)))
    return max(stamps)


def process_started_at(pid: int) -> float:
    try:
        return os.stat(f"/proc/{pid}").st_ctime
    except OSError:
        return time.time()


def due(payload: dict, environ: dict, home: Path, pid: int) -> bool:
    from hooks.context.broadcast import _load_sessions

    if payload.get("agent_id") or payload.get("stop_hook_active"):
        return False
    if environ.get(LAUNCH_ENV) != "1" or environ.get("AGENTIHOOKS_SWARM"):
        return False
    session = _load_sessions().get(payload.get("session_id", ""), {})
    if session.get("name", "").startswith("master@"):
        return False
    if latest_affecting_change(home) <= process_started_at(pid):
        return False
    from scripts.quick import member

    return member.find(environ) is None


@dataclass(frozen=True)
class Original:
    session_id: str
    name: str
    cwd: str
    account: str
    pid: int
    profile: str = ""
    model: str = ""
    effort: str = ""

    @classmethod
    def of(cls, session_id: str, name: str, entry: dict, pid: int, environ: dict) -> Original:
        return cls(
            session_id=session_id,
            name=name,
            cwd=entry.get("cwd") or os.getcwd(),
            account=entry.get("account", ""),
            pid=pid,
            profile=environ.get("AGENTIHOOKS_PROFILE", ""),
            model=environ.get("AGENTIHOOKS_RUN_MODEL", ""),
            effort=environ.get("AGENTIHOOKS_RUN_EFFORT", ""),
        )


def restart_commands(original: Original) -> list[list[str]]:
    exe = shutil.which("agentihooks") or "agentihooks"
    launch = [exe, "init-agent", "--agent", "claude", "--dir", original.cwd, "--name", original.name]
    launch += ["--prompt", NOTE]
    if original.profile:
        launch += ["--profile", original.profile]
    launch += ["--"]
    if original.account:
        launch += ["--route", original.account]
    if original.model:
        launch += ["--model", original.model]
    if original.effort:
        launch += ["--effort", original.effort]
    launch += ["--resume", original.session_id]
    kill = [exe, "terminate-agent", str(original.pid), "--type", "claude", "--force-shared", "--keep-pane"]
    return [kill, launch]


def _closing_marker(pid: int, environ: dict) -> Path:
    from scripts.init_agent import _runtime_dir

    with open(f"/proc/{pid}/stat") as fh:
        ppid = int(fh.read().rsplit(")", 1)[1].split()[1])
    return _runtime_dir(environ) / f"closing-{ppid}"


def live_session_ids() -> list[str]:
    from scripts.terminate_agent import sessions

    return [item.session_id for item in sessions()]


def _retain_exit(record: Path, session_id: str) -> bool:
    deadline = time.monotonic() + 35
    while not record.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    if not record.exists():
        print(f"session-refresh: {session_id} has no native exit record, resume skipped", file=sys.stderr)
        return False
    evidence = json.loads(record.read_text(encoding="utf-8"))
    evidence["session_id"] = session_id
    record.write_text(json.dumps(evidence), encoding="utf-8")
    return True


def _failure(launch: list[str]) -> str:
    """Run the launch and return what it printed when it failed, empty when it worked."""
    done = subprocess.run(launch, stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=False)
    return "" if done.returncode == 0 else f"exit {done.returncode}: {(done.stderr or done.stdout)[-2000:]!r}"


def restart(commands: list[list[str]], marker: Path, session_id: str) -> None:
    record = os.environ.get("AGENTIHOOKS_EXIT_RECORD")
    if not record:
        print(f"session-refresh: {session_id} launcher has no exit recorder, restart skipped", file=sys.stderr)
        return
    kill, launch = commands
    if refused := _failure([*launch[:2], "--dry-run", *launch[2:]]):
        print(f"session-refresh: {session_id} cannot be resumed, restart skipped: {refused}", file=sys.stderr)
        return
    marker.touch()
    done = subprocess.run(kill, stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=False)
    if done.returncode != 0 or session_id in live_session_ids():
        marker.unlink(missing_ok=True)
        print(f"session-refresh: {session_id} still running, resume skipped: {done.stderr!r}", file=sys.stderr)
        return
    if _retain_exit(Path(record), session_id) and (failed := _failure(launch)):
        print(f"session-refresh: {session_id} ended and its resume failed: {failed}", file=sys.stderr)


def on_stop(payload: dict) -> bool:
    from hooks._async import fork_and_call
    from hooks.context.account_sessions import agent_pid
    from hooks.context.broadcast import _load_sessions

    pid, home, session_id = agent_pid(), _home(), payload.get("session_id", "")
    if not session_id or not due(payload, dict(os.environ), home, pid):
        return False
    claim = home / f"refresh-{session_id}-{int(latest_affecting_change(home))}.claim"
    try:
        fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    os.close(fd)
    entry = _load_sessions().get(session_id, {})
    cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    name = cmdline[cmdline.index(b"--name") + 1].decode() if b"--name" in cmdline else session_id[:8]
    commands = restart_commands(Original.of(session_id, name, entry, pid, dict(os.environ)))
    fork_and_call(
        restart,
        commands,
        _closing_marker(pid, dict(os.environ)),
        session_id,
        timeout_sec=600,
        task_name="session-refresh",
    )
    return True
