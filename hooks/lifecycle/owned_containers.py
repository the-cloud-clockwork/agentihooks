"""Judges the containers our drills start: each carries the identity of its starter as a label."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from hooks.lifecycle.liveness import Snapshot
from hooks.lifecycle.owned import audit, observation
from hooks.lifecycle.owned_records import POLICIES, atomic, boot_id

LABEL = "agentihooks.owner"
SEEN = "gc-owned-containers.json"
ASK_SECONDS = 20
STOP_SECONDS = 30
RUNNING = frozenset({"running", "paused", "restarting"})
WAITS = "owner gone, confirmation grace remains"
ENDED = "owner gone for the whole grace"


def _docker(*args: str, timeout: float = ASK_SECONDS) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if done.returncode:
        raise OSError((done.stderr or "").strip()[-200:] or f"docker exit code {done.returncode}")
    return str(done.stdout)


def _listed() -> list[tuple[str, str, str]]:
    shown = f'{{{{.ID}}}} {{{{.State}}}} {{{{.Label "{LABEL}"}}}}'
    lines = _docker("ps", "--all", "--no-trunc", "--filter", f"label={LABEL}", "--format", shown).splitlines()
    rows = [line.split(" ", 2) for line in lines if line.strip()]
    return [(row[0], row[1], row[2] if len(row) == 3 else "") for row in rows if len(row) > 1]


def _starter(owner: str, snap: Snapshot, proc: Path) -> str:
    boot, _, rest = owner.partition(":")
    pid, _, start = rest.partition(":")
    if not boot or not pid.isdecimal() or not start.isdecimal() or not snap.boot_id or boot_id(proc) != snap.boot_id:
        return "unknown"
    if boot != snap.boot_id:
        return "gone"
    return observation({"boot_id": boot, "pid": int(pid), "start_time": int(start)}, proc)


def _seen(home: Path) -> dict[str, float]:
    try:
        found = json.loads((home / SEEN).read_text())
    except (OSError, ValueError):
        return {}
    times = cast(dict[str, Any], found) if isinstance(found, dict) else {}
    return {key: at for key, at in times.items() if isinstance(at, (int, float))}


def _plan(state: str, waited: float, act: bool) -> tuple[str, str]:
    policy = POLICIES["container"]
    if waited < policy.grace_seconds:
        return "keep", WAITS
    action = "stop" if state in RUNNING else "remove"
    return (action if act and policy.ends else f"would {action}"), ENDED


def _end(row: dict[str, Any], home: Path) -> None:
    stop = row["action"] == "stop"
    command = ("stop", "-t", str(STOP_SECONDS), row["id"]) if stop else ("container", "rm", row["id"])
    try:
        _docker(*command, timeout=STOP_SECONDS + ASK_SECONDS)
        outcome = f"{row['action']} done"
    except (OSError, subprocess.SubprocessError) as error:
        outcome = f"{row['action']} failed: {type(error).__name__}"
    audit(home, {"id": row["id"], "kind": "container", "action": outcome, "reason": row["reason"]})


def sweep_containers(
    snap: Snapshot, home: Path, scope: str = "", act: bool = False, proc: Path = Path("/proc")
) -> list[dict[str, Any]]:
    if scope or shutil.which("docker") is None:
        return []
    try:
        listed = _listed()
    except (OSError, subprocess.SubprocessError) as error:
        return [{"kind": "container", "action": "error", "reason": type(error).__name__}]
    before = _seen(home)
    waiting: dict[str, float] = {}
    rows: list[dict[str, Any]] = []
    for name, state, owner in listed:
        row: dict[str, Any] = {"kind": "container", "id": name, "state": state, "owner": owner, "action": "keep"}
        starter = _starter(owner, snap, proc)
        if starter == "gone":
            waiting[name] = min(before.get(name, snap.now), snap.now)
            row["action"], row["reason"] = _plan(state, snap.now - waiting[name], act)
        else:
            row["reason"] = "owner alive" if starter == "alive" else "owner uncertain"
        rows.append(row)
    if waiting != before:
        atomic(home / SEEN, waiting)
    if rows:
        audit(home, {"audit_id": uuid4().hex, "boot_id": snap.boot_id, "containers": rows})
    for row in rows:
        if row["action"] in {"stop", "remove"}:
            _end(row, home)
    return rows
