import contextlib
import json
import os
import sys
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:
    fcntl = None


@contextlib.contextmanager
def _file_lock(path: Path | str) -> Iterator[None]:
    """Best-effort exclusive lock via a sidecar ``<path>.lock`` file.

    Serializes the read-modify-write on the shared JSON stores so concurrent
    sessions don't lose updates.
    No-op if ``fcntl`` is unavailable.
    """
    if fcntl is None:
        yield
        return
    lock_path = Path(str(path) + ".lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        f = open(lock_path, "w")
    except OSError:
        yield
        return
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        finally:
            f.close()


from hooks.common import log
from hooks.config import BASE_CHANNELS, BROADCAST_FILE
from hooks.context import worker_mode
from hooks.proc import ZOMBIE, age, find, folder, start_time


def _sessions_path() -> Path:
    return Path(BROADCAST_FILE).parent / "active-sessions.json"


def _unique_tmp(path: Path) -> Path:
    """A writer-private temp path. A fixed ``.tmp`` is shared by every concurrent
    writer and races ``os.replace`` (lost writes + FileNotFoundError)."""
    return path.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex}.tmp")


def _save_sessions(sessions: dict) -> None:
    path = _sessions_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _unique_tmp(path)
    tmp.write_text(json.dumps(sessions, indent=2))
    os.replace(str(tmp), str(path))


def _stored_sessions() -> dict[str, dict[str, Any]]:
    """The session list as written, empty when there is none. A list that is there and cannot be read raises."""
    try:
        data = json.loads(_sessions_path().read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("the session list is not a mapping")
    return data


def _load_sessions() -> dict[str, dict[str, Any]]:
    try:
        return _stored_sessions()
    except (ValueError, OSError):
        return {}


MASTERS_CHANNEL_PREFIX = "masters."
SESSION_MAX_AGE_SECONDS = 86400
SESSION_SUSPECT_SECONDS = 300
INIT_PID = 1
HANDED_OFF = "handed_off"
SETTLE_S = 60
_RUNNING = ("alive", HANDED_OFF, "suspect")
LAUNCHER = "launcher"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def encode_cwd(cwd: str) -> str:
    """Claude Code encodes cwd for ~/.claude/projects/ by replacing BOTH
    forward slashes and dots with '-'. Example:
        /home/iamroot/dev/antoncore/.claude/worktrees/foo
      → -home-iamroot-dev-antoncore--claude-worktrees-foo
    """
    return cwd.replace("/", "-").replace(".", "-")


def _named(records: list[dict], name: str) -> dict:
    """A launcher's name from this session or the live session it supersedes wins over the given name."""
    for info in records:
        if info.get("named_by") == LAUNCHER and info.get("name"):
            return {"name": info["name"], "named_by": LAUNCHER}
    return {"name": name} if name else {}


def register_session(
    session_id: str,
    pid: int,
    cwd: str,
    model: str,
    account: str = "",
    supersede: bool = True,
    name: str = "",
) -> None:
    """Register a live session.

    One Claude Code pid hosts one active session, so a new session id from the same pid
    supersedes earlier live entries; subagents share the parent's pid and pass
    supersede=False. started_at survives re-registration so age reflects the true start.
    Nothing is stored for process one.
    """
    if pid == INIT_PID:
        return
    from hooks.context.agent_class import of_session
    from hooks.context.project_identity import resolve_project
    from hooks.context.project_sessions import record_session
    from hooks.targets import is_codex_memory_thread

    identity = resolve_project(cwd)
    record_session(session_id, identity)
    agent_class = of_session(os.environ, folder(pid) or cwd) if supersede else ""
    with _file_lock(_sessions_path()):
        sessions = _load_sessions()
        now = _now_iso()
        rivals = (
            [
                info
                for sid, info in sessions.items()
                if sid != session_id and info.get("pid") == pid and info.get("status") == "alive"
            ]
            if pid and supersede and not is_codex_memory_thread(cwd)
            else []
        )
        existing = sessions.get(session_id)
        named = _named([existing or {}, *rivals], name)
        for info in rivals:
            info["status"] = "superseded"
            info["superseded_at"] = now
            info["superseded_by"] = session_id
        started_at = existing.get("started_at", now) if existing else now
        sessions[session_id] = {
            **named,
            "started_at": started_at,
            "last_seen": now,
            "status": "alive",
            "pid": pid,
            "pid_start": start_time(pid),
            "cwd": cwd,
            "model": model,
            "account": account,
            "project": identity.attributes() if identity else None,
            "process_namespace": _local_namespace(),
            "channels": list(BASE_CHANNELS),
            "sub_agent": not supersede,
            "worker_run": worker_mode.active(),
            "agent_class": agent_class,
        }
        _save_sessions(sessions)


def deregister_session(session_id: str) -> None:
    """Hard-delete a session entry. Prefer mark_session_closed for crash-recovery."""
    with _file_lock(_sessions_path()):
        sessions = _load_sessions()
        sessions.pop(session_id, None)
        _save_sessions(sessions)


def _mark_session(pid: int, fields: dict[str, str]) -> int:
    with _file_lock(_sessions_path()):
        sessions = _load_sessions()
        live = [info for info in sessions.values() if info.get("pid") == pid and info.get("status") == "alive"]
        for info in live:
            info.update(fields)
        if live:
            _save_sessions(sessions)
    return len(live)


def _session_mark(pid: int, key: str) -> str:
    here = _local_namespace()
    return next(
        (
            str(info[key])
            for info in _load_sessions().values()
            if info.get("pid") == pid
            and info.get("status") == "alive"
            and info.get(key)
            and not foreign_session(info, here)
        ),
        "",
    )


def name_session(pid: int, name: str) -> int:
    """Give every live session of ``pid`` an agent name; returns how many records carry it."""
    return _mark_session(pid, {"name": name, "named_by": LAUNCHER})


def session_name(pid: int) -> str:
    return _session_mark(pid, "name")


def pin_session(pid: int, swarm: str) -> int:
    return _mark_session(pid, {"swarm": swarm})


def session_swarm(pid: int) -> str:
    return _session_mark(pid, "swarm")


def live_session_ids(pid: int) -> list[str]:
    return [sid for sid, info in _load_sessions().items() if info.get("pid") == pid and info.get("status") == "alive"]


def mark_handed_off(pid: int, target_account: str) -> list[str]:
    """Flip every live session of ``pid`` to status=handed_off; returns their ids."""
    marked = []
    with _file_lock(_sessions_path()):
        sessions = _load_sessions()
        for sid, info in sessions.items():
            if info.get("pid") == pid and info.get("status") == "alive":
                info["status"] = "handed_off"
                info["handed_off_at"] = _now_iso()
                info["handed_off_to"] = target_account
                marked.append(sid)
        if marked:
            _save_sessions(sessions)
    return marked


def session_status(session_id: str) -> dict:
    return dict(_load_sessions().get(session_id) or {})


def mark_session_closed(session_id: str, pid: int | None = None) -> None:
    """Flip a session to status=closed on clean SessionEnd. Keeps the entry
    for the 24h crash-recovery retention window (see SESSION_MAX_AGE_SECONDS)
    instead of deleting it outright. A resumed conversation keeps its id under a new
    process; only that process closes it."""
    with _file_lock(_sessions_path()):
        sessions = _load_sessions()
        entry = sessions.get(session_id)
        if entry is None or (pid is not None and entry.get("pid") not in (None, pid)):
            return
        entry["status"] = "closed"
        entry["last_seen"] = _now_iso()
        _save_sessions(sessions)


def _local_namespace() -> str:
    from scripts.swarm_v2.runtime.process import local_namespace

    return local_namespace()


def foreign_session(info: dict, namespace: str) -> bool:
    """A stamped record this process table cannot judge: another namespace, or an unreadable local one."""
    recorded = info.get("process_namespace") or ""
    return bool(recorded) and recorded != namespace


def _silent(info: dict, now_dt: datetime) -> bool:
    if info.get("status", "alive") not in ("alive", "handed_off"):
        return False
    stamp = info.get("last_seen") or info.get("started_at")
    if not stamp:
        return False
    try:
        seen = _parse_iso(stamp)
    except ValueError:
        return False
    return (now_dt - seen).total_seconds() > SESSION_SUSPECT_SECONDS


def heartbeat_sessions() -> dict[str, int]:
    """Update last_seen for live PIDs, flip dead ones, prune 24h-old."""
    with _file_lock(_sessions_path()):
        return _heartbeat_locked()


def end_sub_agent(payload: dict[str, Any]) -> None:
    """Close a sub agent that stopped; a payload without an agent id ends nothing."""
    agent_id = payload.get("agent_id", "")
    if not agent_id or sys.platform == "win32":
        return
    try:
        if session_status(agent_id):
            mark_session_closed(agent_id)
            heartbeat_sessions()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        log("broadcast sub agent end failed", {"error": str(e)})


def _pid_alive(pid: object) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError):
        return False
    return True


def _retire_init(info: dict[str, object]) -> bool:
    """Mark a live record that names process one dead; returns whether it did."""
    if info.get("pid") != INIT_PID or info.get("status", "alive") not in _RUNNING:
        return False
    info["status"] = "dead"
    return True


def _probe(info: dict, now_iso: str) -> str:
    """The status a local liveness probe leaves on the record; empty when the record is not probed."""
    status = info.get("status", "alive")
    if status not in _RUNNING:
        return ""
    if info.get("pid") and _pid_alive(info["pid"]):
        info["last_seen"] = now_iso
        info["status"] = "alive" if status == "suspect" else status
    else:
        info["status"] = "dead"
    return info["status"]


def _runs_here(info: dict[str, Any], namespace: str) -> bool:
    return (
        info.get("status", "alive") in _RUNNING
        and info.get("pid") not in (None, 0, INIT_PID)
        and not foreign_session(info, namespace)
        and _pid_alive(info["pid"])
    )


def _left(info: dict[str, Any]) -> bool:
    """Whether the recorded process ended although its number still answers: it waits to be reaped, or another process
    took the number."""
    found = find(info["pid"])
    return found is not None and (found.state == ZOMBIE or info.get("pid_start") not in (None, found.start_time))


def _unlisted(sessions: dict[str, dict[str, Any]], here: str) -> dict[str, dict[str, Any]]:
    """The agent processes no session names. Codex opens its session with the first message, so an agent that waits for
    one is found by its process, once it had SETTLE_S to open it."""
    from hooks.context.account_sessions import local_processes

    found: dict[str, dict[str, Any]] = {}
    for harness, pids in local_processes().items():
        for process in filter(None, map(find, pids)):
            named = any(
                info.get("pid") == process.pid and not foreign_session(info, here) and not _left(info)
                for info in sessions.values()
            )
            if not named and age(process) > SETTLE_S:
                found[f"{harness}-{process.pid}-{process.start_time}"] = {"pid": process.pid, "harness": harness}
    return found


def running_agents() -> dict[str, dict[str, Any]]:
    """The session of every agent process that runs here, by session id. Sub agents and a session that cleared its
    context share the process of their agent, so each process counts once, by its oldest session. An unreadable list
    raises, because it says nothing about the agents."""
    here = _local_namespace()
    sessions = _stored_sessions()
    oldest: dict[int, str] = {}
    for sid, info in sorted(sessions.items(), key=lambda row: str(row[1].get("started_at") or "")):
        counts = info.get("status") != HANDED_OFF and not info.get("sub_agent") and _runs_here(info, here)
        if counts and not _left(info):
            oldest.setdefault(info["pid"], sid)
    return {sid: sessions[sid] for sid in oldest.values()} | _unlisted(sessions, here)


def _heartbeat_locked() -> dict[str, int]:
    sessions = _load_sessions()
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat().replace("+00:00", "Z")
    summary = {"alive": 0, "flipped_dead": 0, "pruned": 0, "suspect": 0}
    prune: list[str] = []
    changed = False
    here = _local_namespace()

    for sid, info in list(sessions.items()):
        ts_str = info.get("last_seen") or info.get("started_at")
        if ts_str:
            try:
                ts = _parse_iso(ts_str)
                if (now_dt - ts).total_seconds() > SESSION_MAX_AGE_SECONDS and not _runs_here(info, here):
                    prune.append(sid)
                    continue
            except ValueError:
                pass

        if _retire_init(info):
            summary["flipped_dead"] += 1
            changed = True
            continue
        if foreign_session(info, here):
            if _silent(info, now_dt):
                info["status"] = "suspect"
                summary["suspect"] += 1
                changed = True
            continue
        probed = _probe(info, now_iso)
        summary["alive"] += probed == "alive"
        summary["flipped_dead"] += probed == "dead"
        changed = changed or bool(probed)

    for sid in prune:
        del sessions[sid]
        summary["pruned"] += 1
        changed = True

    summary["total"] = len(sessions)
    if changed:
        _save_sessions(sessions)
    return summary


def get_active_sessions(cleanup: bool = False, include_all: bool = False) -> dict[str, dict[str, Any]]:
    """Return session entries from the registry.

    By default returns only entries with status="alive" — this matches the
    semantic of "active".
    Pass include_all=True to get the full registry including superseded,
    closed, and dead entries.

    When cleanup=True, entries whose PID is gone are marked "dead" (not
    deleted — preserved for the 24h retention window).
    """
    if not cleanup:
        sessions = _load_sessions()
    else:
        with _file_lock(_sessions_path()):
            sessions = _load_sessions()
            changed = False
            here = _local_namespace()
            for sid, info in sessions.items():
                pid = info.get("pid")
                if not pid or info.get("status") in ("dead", "closed", "superseded"):
                    continue
                if _retire_init(info):
                    changed = True
                    continue
                if foreign_session(info, here):
                    continue
                try:
                    os.kill(pid, 0)
                except (OSError, ProcessLookupError):
                    info["status"] = "dead"
                    changed = True
            if changed:
                _save_sessions(sessions)
    if include_all:
        return sessions
    return {sid: info for sid, info in sessions.items() if info.get("status") == "alive"}
