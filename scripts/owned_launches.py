from __future__ import annotations

import contextlib
import json
import math
import os
import stat
import sys
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple, TypedDict, TypeGuard, TypeVar, cast
from uuid import uuid4

from scripts.platform_compat import account_home, file_lock

Child = TypeVar("Child")
JOB_SECONDS = 6 * 3600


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
    ends: bool = False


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
        "process", "service or probe", "owner identity and active clients", 60, 30, "TERM", "KILL", True, ends=True
    ),
    "hook-helper": Policy(
        "process",
        "calling agent or bounded hook execution",
        "caller identity or boot-scoped execution deadline",
        30,
        30,
        "TERM",
        "KILL",
        ends=True,
    ),
    "serena-server": Policy(
        "process", "router or worktree", "owner identity and bindings", 60, 30, "TERM", "KILL", True, ends=True
    ),
    "codex-app-server": Policy(
        "process",
        "execution supervisor",
        "exact execution identity and clients",
        60,
        30,
        "TERM",
        "KILL",
        True,
        ends=True,
    ),
    "codex-attach": Policy("process", "execution", "exact execution identity", 30, 30, "TERM", "KILL", ends=True),
    "codex-inbox": Policy(
        "process", "execution supervisor", "exact execution identity", 30, 30, "TERM", "KILL", ends=True
    ),
    "herdr-pane": Policy(
        "pane", "execution", "agent and pane identity", 60, 30, "close request", "close after fresh observation"
    ),
    "herdr-session": Policy(
        "process", "task or hive", "session identity and all pane occupants", 60, 30, "TERM", "KILL", True, ends=True
    ),
    "trial-server": Policy(
        "process", "trial", "exact trial owner and clients", 30, 30, "TERM", "KILL", True, ends=True
    ),
    "proof-server": Policy(
        "process", "proof", "exact proof owner and clients", 30, 30, "TERM", "KILL", True, ends=True
    ),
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
        "process", "machine service", "unit or store ownership and consumers", 60, 30, "TERM", "KILL", ends=True
    ),
    "bounded-child": Policy(
        "process",
        "waiting caller or bounded execution",
        "caller identity or execution deadline",
        30,
        30,
        "TERM",
        "KILL",
        ends=True,
    ),
}


def state_home(home: Path | None = None) -> Path:
    if home is not None:
        return home
    value = os.environ.get("AGENTIHOOKS_OWNED_REGISTRY_HOME")
    root = Path(value) if value is not None else account_home() / ".agentihooks"
    if not root.is_absolute():
        raise ValueError("ownership registry needs an absolute home")
    return root


def boot_id(proc: Path) -> str:
    try:
        return (proc / "sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def identity(pid: int | None, proc: Path) -> dict[str, Any] | None:
    boot = boot_id(proc)
    if type(pid) is not int or pid <= 0 or not boot:
        return None
    try:
        start = int((proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None
    return {"boot_id": boot, "pid": pid, "start_time": start} if start > 0 else None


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
    if hasattr(os, "O_DIRECTORY"):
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
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError) as exc:
            records.append({"id": path.stem, "error": f"unreadable launch record: {type(exc).__name__}"})
    return records


def directory_identity(path: Path, proc: Path) -> dict[str, Any] | None:
    try:
        path = path.resolve(strict=True)
        info = path.stat()
        boot = boot_id(proc)
        if not stat.S_ISDIR(info.st_mode) or not boot:
            return None
        return {"kind": "directory", "boot_id": boot, "path": str(path), "device": info.st_dev, "inode": info.st_ino}
    except (OSError, RuntimeError):
        return None


def record_directory(kind: str, path: Path, home: Path) -> None:
    """Record a folder this package made by its device and inode; the folder stays though the record cannot be written."""
    try:
        policy = POLICIES.get(kind)
        if policy is None or policy.resource != "directory":
            raise ValueError(f"unregistered folder kind: {kind}")
        info, record_id = path.lstat(), uuid4().hex
        atomic(
            record_path(home, record_id),
            {
                "id": record_id,
                "kind": kind,
                "identity": {"path": str(path.resolve()), "device": info.st_dev, "inode": info.st_ino},
                "owner": None,
                "created_at": time.time(),
                "scope": str(path.resolve()),
                "protected": policy.protected,
                "phase": "made",
            },
        )
    except (OSError, ValueError) as exc:
        print(f"{kind} made without an ownership record: {exc}", file=sys.stderr)


def prepare_process(
    kind: str,
    *,
    owner_directory: Path | None = None,
    owner_pid: int | None = None,
    home: Path | None = None,
    proc: Path = Path("/proc"),
    exec_digest: str | None = None,
) -> str:
    if (owner_directory is None) == (owner_pid is None):
        raise ValueError("launch ticket needs exactly one owner")
    owner = directory_identity(owner_directory, proc) if owner_directory is not None else identity(owner_pid, proc)
    policy = POLICIES.get(kind)
    if policy is None or policy.resource != "process":
        raise ValueError(f"unregistered process kind: {kind}")
    if not all((policy.owner, policy.liveness, policy.graceful, policy.forced)):
        raise ValueError(f"incomplete ownership policy kind: {kind}")
    record_id = uuid4().hex
    atomic(
        record_path(state_home(home), record_id),
        {
            "id": record_id,
            "kind": kind,
            "identity": None,
            "owner": owner,
            "created_at": time.time(),
            "scope": str(owner_directory.resolve()) if owner_directory is not None else "",
            "protected": policy.protected,
            "phase": "pending",
            **({"exec_digest": exec_digest} if exec_digest is not None else {}),
        },
    )
    return record_id


def stdio_identity(pid: int, proc: Path = Path("/proc")) -> dict[str, str] | None:
    try:
        folder = proc / str(pid)
        result = {str(fd): (folder / "fd" / str(fd)).readlink().as_posix() for fd in (0, 1)}
        for fd in (0, 1):
            flags = next(
                line.split()[1]
                for line in (folder / "fdinfo" / str(fd)).read_text().splitlines()
                if line.startswith("flags:")
            )
            if not result[str(fd)].startswith("pipe:[") or int(flags, 8) & os.O_ACCMODE != fd:
                return None
        return result
    except (OSError, ValueError, StopIteration):
        return None


def claim_process(
    record_id: str,
    pid: int,
    *,
    home: Path,
    proc: Path = Path("/proc"),
    stateless_http: bool | None = None,
    stdio: bool = False,
    exec_digest: str | None = None,
) -> None:
    if stdio and stateless_http is not None:
        raise ValueError("launch ticket has conflicting client modes")
    path = record_path(home, record_id)
    with file_lock(home / "owned-launches.lock"):
        if path.is_symlink():
            raise ValueError("launch ticket is a symbolic link")
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError("invalid launch ticket")
        record = cast(dict[str, Any], value)
        policy = POLICIES.get(record.get("kind", ""))
        if record.get("id") != record_id or policy is None or policy.resource != "process":
            raise ValueError("invalid launch ticket identity")
        if exec_digest is not None and record.get("exec_digest") != exec_digest:
            raise ValueError("launch ticket command binding differs")
        current = identity(pid, proc)
        if record.get("identity") is not None and record["identity"] != current:
            if current is None:
                return
            raise ValueError("launch ticket process identity differs")
        record.update(identity=current, phase="running")
        if (stateless_http is not None or stdio) and current is not None:
            mode = "stdio" if stdio else ("stateless-http" if stateless_http else "sessionful-http")
            if record.get("client_mode", mode) != mode:
                raise ValueError("launch ticket client mode differs")
            record["client_mode"] = mode
            if stdio:
                endpoints = stdio_identity(pid, proc)
                if "stdio" in record and record["stdio"] != endpoints:
                    raise ValueError("launch ticket stdio identity differs")
                record["stdio"] = endpoints
        atomic(path, record)


class Ticket(NamedTuple):
    record_id: str = ""
    home: Path = Path()

    def finish(self, child: object) -> None:
        """Remove the launch record of a reaped child; a child that may still run keeps it."""
        if self.record_id and getattr(child, "returncode", None) is not None:
            with contextlib.suppress(OSError, ValueError):
                record_path(self.home, self.record_id).unlink(missing_ok=True)


def _reserve(kind: str, home: Path, owner_directory: Path | None, owner_pid: int | None, seconds: int | None) -> str:
    if (owner_directory, owner_pid, seconds).count(None) != 2:
        raise ValueError("launch ticket needs exactly one owner")
    if seconds is not None:
        return prepare_job(kind, seconds, home=home)
    return prepare_process(kind, owner_directory=owner_directory, owner_pid=owner_pid, home=home)


def started(
    kind: str,
    start: Callable[[], Child],
    owner_directory: Path | None = None,
    *,
    owner_pid: int | None = None,
    seconds: int | None = None,
) -> tuple[Child, Ticket]:
    """Start a child with its launch record, owned by a state folder, a waiting process or a time limit in seconds; the
    child starts though the record cannot be written."""
    ticket, failure = Ticket(), ""
    try:
        home = state_home().resolve()
        ticket = Ticket(_reserve(kind, home, owner_directory, owner_pid, seconds), home)
    except (OSError, ValueError) as exc:
        failure = str(exc)
    child = start()
    pid = getattr(child, "pid", None)
    if ticket.record_id and type(pid) is int:
        try:
            claim_process(ticket.record_id, pid, home=ticket.home)
        except (OSError, ValueError) as exc:
            failure = str(exc)
    if failure:
        print(f"{kind} started without an ownership record: {failure}", file=sys.stderr)
    return child, ticket


def recorded(
    kind: str,
    start: Callable[[], Child],
    owner_directory: Path | None = None,
    *,
    owner_pid: int | None = None,
    seconds: int | None = None,
) -> Child:
    return started(kind, start, owner_directory, owner_pid=owner_pid, seconds=seconds)[0]


def job(start: Callable[[], Child], seconds: int = JOB_SECONDS) -> Child:
    """Start a detached job owned by its time limit. The records of ended jobs go first: a service pod has no sweep."""
    with contextlib.suppress(OSError, ValueError):
        _drop_ended(state_home().resolve(), "bounded-child")
    return recorded("bounded-child", start, seconds=seconds)


def _drop_ended(home: Path, kind: str, proc: Path = Path("/proc")) -> None:
    for record in read_records(home):
        target = record.get("identity")
        if record.get("kind") != kind or not valid_identity(target):
            continue
        current = identity(target["pid"], proc)
        if current != target and (current is not None or not (proc / str(target["pid"])).exists()):
            record_path(home, record["id"]).unlink(missing_ok=True)


@contextlib.contextmanager
def waited(start: Callable[[], Child]) -> Generator[Child]:
    """Start a child this process waits for and owns; its record goes once the child is reaped."""
    child, ticket = started("bounded-child", start, owner_pid=os.getpid())
    try:
        yield child
    finally:
        ticket.finish(child)


def claim_environment(
    *,
    stateless_http: bool | None = None,
    stdio: bool = False,
    proc: Path = Path("/proc"),
    exec_digest: str | None = None,
) -> tuple[str, Path] | None:
    record_id = os.environ.pop("AGENTIHOOKS_OWNED_LAUNCH", "")
    raw_home = os.environ.pop("AGENTIHOOKS_OWNED_HOME", "")
    if not record_id:
        return None
    home = Path(raw_home)
    if not raw_home or not home.is_absolute():
        raise ValueError("launch ticket needs an absolute durable home")
    claim_process(
        record_id,
        os.getpid(),
        home=home,
        proc=proc,
        stateless_http=stateless_http,
        stdio=stdio,
        exec_digest=exec_digest,
    )
    os.environ["AGENTIHOOKS_OWNED_REGISTRY_HOME"] = str(home)
    return record_id, home


def prepare_job(
    kind: str,
    timeout_sec: int,
    *,
    home: Path,
    proc: Path = Path("/proc"),
    parent_pid: int | None = None,
    scope: str = "",
    exec_digest: str | None = None,
) -> str:
    policy = POLICIES.get(kind)
    if policy is None or policy.resource != "process":
        raise ValueError(f"unregistered process kind: {kind}")
    if not all((policy.owner, policy.liveness, policy.graceful, policy.forced)) or type(timeout_sec) is not int:
        raise ValueError("incomplete job ownership")
    launcher = identity(os.getpid() if parent_pid is None else parent_pid, proc)
    try:
        uptime = float((proc / "uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        uptime = float("nan")
    owner = (
        {
            "kind": "execution",
            "boot_id": launcher["boot_id"],
            "launcher": launcher,
            "deadline": uptime + max(1, timeout_sec),
        }
        if launcher is not None and math.isfinite(uptime) and uptime >= 0
        else None
    )
    record_id = uuid4().hex
    atomic(
        record_path(home, record_id),
        {
            "id": record_id,
            "kind": kind,
            "identity": None,
            "owner": owner,
            "created_at": time.time(),
            "scope": scope,
            "protected": policy.protected,
            "phase": "pending",
            **({"exec_digest": exec_digest} if exec_digest is not None else {}),
        },
    )
    return record_id


def record_reaped(record_id: str, pid: int, status: int, *, home: Path) -> None:
    path = record_path(home, record_id)
    with file_lock(home / "owned-launches.lock"):
        record = _read_record(path, record_id)
        target = record.get("identity")
        if (
            type(pid) is not int
            or pid <= 0
            or target is not None
            and (not valid_identity(target) or target["pid"] != pid)
        ):
            raise ValueError("reaped child identity differs")
        record.update(
            phase="reaped", reaped_pid=pid, outcome=f"reaped with exit code {os.waitstatus_to_exitcode(status)}"
        )
        atomic(path, record)


def record_outcome(record_id: str, pid: int, outcome: str, *, home: Path, proc: Path = Path("/proc")) -> None:
    path = record_path(home, record_id)
    with file_lock(home / "owned-launches.lock"):
        record = _read_record(path, record_id)
        current = identity(pid, proc)
        if current is None or current != record.get("identity"):
            raise ValueError("result publisher does not own the recorded worker")
        record["outcome"] = outcome
        atomic(path, record)


def _read_record(path: Path, record_id: str) -> dict[str, Any]:
    if path.is_symlink():
        raise ValueError("launch ticket is a symbolic link")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError("invalid launch ticket")
    record = cast(dict[str, Any], value)
    if record.get("id") != record_id:
        raise ValueError("invalid launch ticket identity")
    return record
