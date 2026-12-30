from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict, TypeGuard, cast
from uuid import uuid4

from hooks.proc import find


class ProcessIdentity(TypedDict):
    boot_id: str
    pid: int
    start_time: int


@dataclass(frozen=True)
class Policy:
    resource: str
    owner: str
    liveness: str
    grace_seconds: float
    force_after_seconds: float
    graceful: str
    forced: str
    server: bool = False
    protected: bool = False


@dataclass(frozen=True)
class LaunchContext:
    scope: str = ""
    protected: bool = False


POLICIES = {
    "agent": Policy(
        "process",
        "execution",
        "agent process and seat identity",
        0,
        30,
        "retain while live",
        "retain while live",
        protected=True,
    ),
    "operator-session": Policy(
        "process",
        "operator",
        "operator session identity",
        0,
        30,
        "retain while live",
        "retain while live",
        protected=True,
    ),
    "tool-server": Policy(
        "process", "service or probe", "owner identity and active clients", 60, 30, "TERM", "KILL", True
    ),
    "hook-helper": Policy("process", "calling agent", "exact owner identity", 30, 30, "TERM", "KILL"),
    "serena-server": Policy(
        "process", "router or worktree", "owner identity and bindings", 60, 30, "TERM", "KILL", True
    ),
    "codex-app-server": Policy(
        "process", "execution supervisor", "exact execution identity and clients", 60, 30, "TERM", "KILL", True
    ),
    "codex-attach": Policy("process", "execution", "exact execution identity", 30, 30, "TERM", "KILL"),
    "codex-inbox": Policy("process", "execution supervisor", "exact execution identity", 30, 30, "TERM", "KILL"),
    "herdr-pane": Policy(
        "pane", "execution", "agent and pane identity", 60, 30, "close request", "close after fresh observation"
    ),
    "herdr-session": Policy(
        "process", "task or hive", "session identity and all pane occupants", 60, 30, "TERM", "KILL", True
    ),
    "trial-server": Policy("process", "trial", "exact trial owner and clients", 30, 30, "TERM", "KILL", True),
    "proof-server": Policy("process", "proof", "exact proof owner and clients", 30, 30, "TERM", "KILL", True),
    "install-folder": Policy(
        "directory",
        "installation",
        "creation identity and all consumers",
        86400,
        60,
        "retire",
        "remove verified directory",
    ),
    "container": Policy(
        "container",
        "service or task",
        "immutable container identity and consumers",
        259200,
        30,
        "stop",
        "kill verified container",
    ),
    "scheduler-supervisor": Policy(
        "process", "machine service", "unit or store ownership and consumers", 60, 30, "TERM", "KILL", True
    ),
    "bounded-child": Policy("process", "waiting caller", "exact caller identity", 30, 30, "TERM", "KILL"),
}


def state_home(home: Path | None = None) -> Path:
    if home is not None:
        return home
    from hooks.config import AGENTIHOOKS_HOME

    return Path(AGENTIHOOKS_HOME)


def boot_id(proc: Path) -> str:
    try:
        return (proc / "sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def identity(pid: int | None, proc: Path) -> dict[str, Any] | None:
    boot = boot_id(proc)
    row = find(pid, proc) if pid is not None else None
    if row is None or not boot:
        return None
    return {"boot_id": boot, "pid": row.pid, "start_time": row.start_time}


def valid_identity(value: Any) -> TypeGuard[ProcessIdentity]:
    if not isinstance(value, dict):
        return False
    item = cast(dict[str, Any], value)
    boot, pid, start = item.get("boot_id"), item.get("pid"), item.get("start_time")
    return isinstance(boot, str) and bool(boot) and type(pid) is int and pid > 0 and type(start) is int and start > 0


def atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}")
    with temporary.open("x", encoding="utf-8") as stream:
        os.chmod(temporary, 0o600)
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def record_path(home: Path, record_id: str) -> Path:
    if len(record_id) != 32 or any(char not in "0123456789abcdef" for char in record_id):
        raise ValueError("invalid ownership record identity")
    return home / "owned-launches" / f"{record_id}.json"


def record_process(
    kind: str,
    pid: int,
    *,
    owner_pid: int | None = None,
    home: Path | None = None,
    proc: Path = Path("/proc"),
    now: float | None = None,
    context: LaunchContext = LaunchContext(),
) -> str:
    policy = POLICIES.get(kind)
    if policy is None or policy.resource != "process":
        raise ValueError(f"unregistered process kind: {kind}")
    if not all((policy.owner, policy.liveness, policy.graceful, policy.forced)):
        raise ValueError(f"incomplete ownership policy kind: {kind}")
    record_id = uuid4().hex
    record = {
        "id": record_id,
        "kind": kind,
        "identity": identity(pid, proc),
        "owner": identity(owner_pid, proc),
        "created_at": time.time() if now is None else now,
        "scope": context.scope,
        "protected": context.protected or policy.protected,
        "phase": "running",
    }
    atomic(record_path(state_home(home), record_id), record)
    return record_id


def read_records(home: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in sorted((home / "owned-launches").glob("*.json")):
        try:
            if path.is_symlink():
                raise ValueError("ownership record is a symbolic link")
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("ownership record must be an object")
            record = cast(dict[str, Any], value)
            record_id = record.get("id")
            if not isinstance(record_id, str) or path != record_path(home, record_id):
                raise ValueError("ownership record identity differs from its file")
            records.append(record)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            records.append({"id": path.stem, "error": f"unreadable launch record: {type(exc).__name__}"})
    return records
