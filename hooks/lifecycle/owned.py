from __future__ import annotations

import hashlib
import json
import math
import os
import signal
import stat
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from hooks.lifecycle.liveness import Snapshot
from hooks.lifecycle.owned_clients import children as child_processes
from hooks.lifecycle.owned_clients import clients as clients
from hooks.lifecycle.owned_clients import publish_clients as publish_clients
from hooks.lifecycle.owned_folders import (
    CHANGED,
    FOLDER_GONE,
    Users,
    folder_registry,
    is_folder,
    plan_folder,
    remove_folder,
    unrecorded,
)
from hooks.lifecycle.owned_records import POLICIES as POLICIES
from hooks.lifecycle.owned_records import atomic, boot_id, read_records, record_path, valid_identity
from hooks.lifecycle.owned_records import record_process as record_process
from hooks.proc import find

__all__ = ["POLICIES", "approve_audit", "publish_clients", "read_records", "record_process", "sweep_owned"]

DAY_SECONDS = 86400
GONE = "resource gone"
AGENT = "live agent or uncertain descendant in resource tree"
NEVER_CLAIMED = "launch never claimed"
EARLIER_BOOT = "started before this boot"
ENDED = {NEVER_CLAIMED, EARLIER_BOOT, FOLDER_GONE}
CODEX_RENEWAL = ("agentihooks", "codex", "refresh")


def observation(value: Any, proc: Path, *, uptime: float | None = None) -> str:
    owner = cast(dict[str, Any], value) if isinstance(value, dict) else {}
    if owner.get("kind") == "execution":
        launcher, deadline = owner.get("launcher"), owner.get("deadline")
        if (
            not valid_identity(launcher)
            or owner.get("boot_id") != launcher["boot_id"]
            or boot_id(proc) != launcher["boot_id"]
            or not isinstance(deadline, (int, float))
            or isinstance(deadline, bool)
            or not math.isfinite(deadline)
            or uptime is None
            or not math.isfinite(uptime)
            or uptime < 0
        ):
            return "unknown"
        return "alive" if uptime < deadline else "gone"
    if owner.get("kind") == "directory":
        path, device, inode = owner.get("path"), owner.get("device"), owner.get("inode")
        if (
            not isinstance(path, str)
            or not Path(path).is_absolute()
            or type(device) is not int
            or type(inode) is not int
            or inode <= 0
            or not owner.get("boot_id")
            or boot_id(proc) != owner["boot_id"]
        ):
            return "unknown"
        try:
            info = Path(path).stat()
        except FileNotFoundError:
            return "gone"
        except OSError:
            return "unknown"
        same = stat.S_ISDIR(info.st_mode) and info.st_dev == device and info.st_ino == inode
        return "alive" if same else "gone"
    if not valid_identity(value) or boot_id(proc) != value["boot_id"]:
        return "unknown"
    row = find(value["pid"], proc)
    if row is not None:
        return "alive" if row.start_time == value["start_time"] and row.state != "Z" else "gone"
    try:
        (proc / str(value["pid"])).stat()
    except FileNotFoundError:
        return "gone"
    except OSError:
        return "unknown"
    return "unknown"


def protected_agent(pid: int, snap: Snapshot, proc: Path) -> bool:
    pending = [pid]
    seen: set[int] = set()
    while pending:
        child = pending.pop()
        if child in seen or len(seen) >= 1024:
            return True
        seen.add(child)
        row = find(child, proc)
        if row is None:
            return True
        if row.state == "Z":
            continue
        if child in snap.sessions:
            return True
        if not row.argv:
            return True
        names = tuple(Path(arg).name for arg in row.argv[:4])
        commands = {row.comm, *(names[:-3] if names[-3:] == CODEX_RENEWAL else names[:3])}
        agent_path = any("claude-code" in arg or "@openai/codex" in arg for arg in row.argv[:3])
        if agent_path or commands & {"claude", "codex", "copilot", "claude.exe", "codex.exe"}:
            return True
        try:
            pending.extend(child_processes(child, proc))
        except (OSError, ValueError):
            return True
    return False


def live_agent(record: dict[str, Any], snap: Snapshot, proc: Path) -> bool:
    pid = record["identity"]["pid"]
    if record["kind"] == "codex-app-server" and record.get("client_mode") is None:
        return pid in snap.sessions
    return protected_agent(pid, snap, proc)


def fingerprint(record: dict[str, Any]) -> str:
    value = {
        key: record.get(key)
        for key in ("id", "kind", "identity", "owner", "protected", "created_at", "scope", "client_mode", "stdio")
    }
    policy = POLICIES.get(record.get("kind", ""))
    value["policy"] = asdict(policy) if policy is not None else None
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def reaped(record: dict[str, Any]) -> bool:
    policy = POLICIES.get(record.get("kind", ""))
    return (
        not record.get("error")
        and policy is not None
        and policy.resource == "process"
        and record.get("phase") == "reaped"
        and type(record.get("reaped_pid")) is int
        and record["reaped_pid"] > 0
        and isinstance(record.get("outcome"), str)
    )


def day_old(record: dict[str, Any], snap: Snapshot) -> bool:
    created: object = record.get("created_at")
    if not isinstance(created, (int, float)) or isinstance(created, bool):
        return False
    return math.isfinite(created) and snap.now - created > DAY_SECONDS


def reason(record: dict[str, Any], snap: Snapshot, home: Path, proc: Path) -> tuple[bool, str]:
    policy = POLICIES.get(record.get("kind", ""))
    if reaped(record):
        return False, "resource gone"
    if record.get("error") or not valid_identity(record.get("identity")):
        unclaimed = record.get("phase") == "pending" and record.get("identity") is None and day_old(record, snap)
        return False, NEVER_CLAIMED if unclaimed else "unproven launch identity"
    if policy is None or policy.resource != "process":
        return False, "resource adapter unavailable"
    target = record["identity"]
    known = bool(snap.boot_id) and boot_id(proc) == snap.boot_id
    if not known or target["boot_id"] != snap.boot_id:
        return False, EARLIER_BOOT if known and day_old(record, snap) else "boot identity uncertain or changed"
    status = observation(target, proc)
    row = find(target["pid"], proc)
    if row is not None and row.start_time != target["start_time"]:
        return False, CHANGED
    if status != "alive":
        return False, "resource gone" if status == "gone" else "resource identity uncertain"
    if record.get("protected"):
        return False, "operator or protected service"
    owner = observation(record.get("owner"), proc, uptime=snap.uptime)
    if owner != "gone":
        return False, "owner alive" if owner == "alive" else "owner uncertain"
    if live_agent(record, snap, proc):
        return False, AGENT
    connected = clients(record, snap, home, proc)
    if connected is not False:
        return False, "client connected" if connected is True else "client state uncertain"
    since = record.get("orphaned_at")
    if (
        since is None
        or not math.isfinite(float(since))
        or not math.isfinite(snap.uptime)
        or snap.uptime - float(since) < policy.grace_seconds
    ):
        return False, "owner gone, confirmation grace remains"
    return True, "owner gone and no client"


def audit(home: Path, report: dict[str, Any]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    path = home / "gc-owned.jsonl"
    if path.exists() and path.stat().st_size >= 8 * 1024 * 1024:
        path.replace(home / "gc-owned.previous.jsonl")
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(report, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def approve_audit(home: Path, audit_id: str, comparisons: dict[str, str], *, proc: Path = Path("/proc")) -> None:
    report = None
    for line in (home / "gc-owned.jsonl").read_text().splitlines():
        entry = json.loads(line)
        if entry.get("audit_id") == audit_id and "records" in entry:
            report = entry
    if report is None or not report["boot_id"] or report["boot_id"] != boot_id(proc):
        raise ValueError("audit boot or identity does not match this machine")
    candidates = {row["id"]: row["fingerprint"] for row in report["records"] if row["action"] == "would terminate"}
    if not candidates or set(candidates) != set(comparisons) or not all(text.strip() for text in comparisons.values()):
        raise ValueError("independent comparison is required for every audited candidate")
    atomic(home / "gc-owned-reviewed-audit.json", report)
    atomic(
        home / "gc-owned-reviewed.json",
        {
            "boot_id": report["boot_id"],
            "audit_id": audit_id,
            "digest": hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest(),
            "candidates": candidates,
            "comparisons": comparisons,
        },
    )


def reviewed(home: Path, record: dict[str, Any], boot: str) -> bool:
    try:
        receipt = json.loads((home / "gc-owned-reviewed.json").read_text())
        original = json.loads((home / "gc-owned-reviewed-audit.json").read_text())
        digest = hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()
        return (
            receipt["digest"] == digest
            and receipt["audit_id"] == original["audit_id"]
            and receipt["boot_id"] == original["boot_id"] == boot
            and receipt["candidates"].get(record["id"]) == fingerprint(record)
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def send_signal(record: dict[str, Any], sig: int, proc: Path, *, home: Path, snap: Snapshot) -> None:
    target = record["identity"]
    handle = os.pidfd_open(target["pid"])
    try:
        safe, why = reason(record, snap, home, proc)
        if not safe:
            raise ProcessLookupError(why)
        signal.pidfd_send_signal(handle, sig)
    finally:
        os.close(handle)


def update_observation(record: dict[str, Any], why: str, snap: Snapshot, home: Path) -> None:
    changed = False
    if why == "owner gone, confirmation grace remains" and "orphaned_at" not in record:
        record["orphaned_at"] = snap.uptime
        changed = True
    elif (
        why in {AGENT, "owner alive", "owner uncertain", "client connected", "client state uncertain"}
        and "orphaned_at" in record
    ):
        record.pop("orphaned_at")
        record.update(phase="running", term_sent=False)
        changed = True
    if changed:
        atomic(record_path(home, record["id"]), record)


def stage(record: dict[str, Any], snap: Snapshot, home: Path) -> str:
    if record.get("phase") == "terminating" and record.get("term_sent") is True:
        return "kill" if snap.uptime >= record["deadline"] else "would terminate"
    policy = POLICIES[record["kind"]]
    record.update(phase="terminating", term_sent=False, deadline=snap.uptime + policy.force_after_seconds)
    atomic(record_path(home, record["id"]), record)
    return "term"


def plan_record(
    record: dict[str, Any], snap: Snapshot, home: Path, act: bool, proc: Path, users: Users
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": record["id"],
        "fingerprint": fingerprint(record),
        "action": "keep",
        "kind": record.get("kind"),
        "identity": record.get("identity"),
        "owner": record.get("owner"),
        "outcome": record.get("outcome", ""),
    }
    try:
        if is_folder(record):
            row["action"], row["reason"] = plan_folder(record, users, home, act)
            return row
        candidate, row["reason"] = reason(record, snap, home, proc)
        update_observation(record, row["reason"], snap, home)
        if candidate:
            allowed = act and (POLICIES[record["kind"]].ends or reviewed(home, record, snap.boot_id))
            row["action"] = stage(record, snap, home) if allowed else "would terminate"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        row.update(action="keep", reason=f"uncertain record: {type(exc).__name__}")
    return row


def retire_record(record: dict[str, Any], why: str, home: Path, proc: Path, audit_id: str, registry: Path) -> None:
    try:
        ended = observation(record["identity"], proc) == "gone" or (reaped(record) and record["identity"] is None)
        if ended or why in ENDED:
            record_path(registry, record["id"]).unlink(missing_ok=True)
            (home / "owned-clients" / f"{record['id']}.json").unlink(missing_ok=True)
    except OSError as exc:
        audit(
            home, {"audit_id": audit_id, "id": record["id"], "action": "record retained", "reason": type(exc).__name__}
        )


def act_folder(record: dict[str, Any], row: dict[str, Any], snap: Snapshot, home: Path, proc: Path) -> None:
    try:
        why = remove_folder(record, snap, proc)
    except OSError as exc:
        why = f"removal failed: {type(exc).__name__}"
    audit(
        home,
        {
            "id": record["id"],
            "path": record["identity"]["path"],
            "action": "kept after refusal" if why else "removed",
            "reason": why or row["reason"],
        },
    )


def act_record(record: dict[str, Any], row: dict[str, Any], snap: Snapshot, home: Path, proc: Path) -> None:
    if row["action"] == "remove":
        act_folder(record, row, snap, home, proc)
        return
    try:
        send_signal(record, signal.SIGTERM if row["action"] == "term" else signal.SIGKILL, proc, home=home, snap=snap)
        if row["action"] == "term":
            record["term_sent"] = True
            atomic(record_path(home, record["id"]), record)
        outcome = f"{row['action']} sent"
    except (OSError, ValueError, AttributeError) as exc:
        row.update(action="keep", reason=f"signal refused: {type(exc).__name__}")
        outcome = "kept after refusal"
    audit(home, {"id": record["id"], "action": outcome, "reason": row["reason"]})


def sweep_owned(
    snap: Snapshot,
    home: Path,
    scope: str = "",
    act: bool = False,
    *,
    proc: Path = Path("/proc"),
) -> dict[str, Any]:
    started = time.process_time_ns()
    children = os.times()
    report: dict[str, Any] = {
        "audit_id": uuid4().hex,
        "boot_id": snap.boot_id,
        "records": [],
        "cpu_ns": 0,
        "child_cpu_ns": 0,
    }
    pending: list[tuple[dict[str, Any], dict[str, Any]]] = []
    retired: list[tuple[dict[str, Any], str, Path]] = []
    found = [(record, registry) for registry in (home, folder_registry(home)) for record in read_records(registry)]
    users = Users(snap, proc)
    report["unrecorded_folders"] = unrecorded(home, [record for record, _ in found])
    for record, registry in found:
        if scope and (
            not isinstance(record.get("scope"), str)
            or not record["scope"]
            or not Path(record["scope"]).is_relative_to(scope)
        ):
            continue
        row = plan_record(record, snap, registry, act, proc, users)
        report["records"].append(row)
        if row["action"] in {"term", "kill", "remove"}:
            pending.append((record, row))
        if row["reason"] in {GONE, *ENDED} or (row["reason"] == CHANGED and not is_folder(record)):
            retired.append((record, row["reason"], registry))
    report["cpu_ns"] = time.process_time_ns() - started
    audit(home, report)
    for record, why, registry in retired:
        retire_record(record, why, home, proc, report["audit_id"], registry)
    for record, row in pending:
        act_record(record, row, snap, home, proc)
    current_children = os.times()
    report["child_cpu_ns"] = int(
        (
            current_children.children_user
            + current_children.children_system
            - children.children_user
            - children.children_system
        )
        * 1_000_000_000
    )
    report["cpu_ns"] = time.process_time_ns() - started
    return report
