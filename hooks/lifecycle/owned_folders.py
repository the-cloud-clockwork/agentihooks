"""Judges recorded install folders for the sweep: rendered profile homes, kept while anything may still use them."""

from __future__ import annotations

import math
import os
import stat
from functools import cached_property
from pathlib import Path
from typing import Any, cast

from hooks.lifecycle.codex_homes import references
from hooks.lifecycle.liveness import Snapshot
from hooks.lifecycle.owned_records import POLICIES, atomic, record_path
from hooks.proc import Process
from scripts.profiles import homes

FOLDER_GONE = "folder gone"
UNUSED = "unused for the whole grace"
WAITS = "unused, confirmation grace remains"
CHANGED = "resource identity changed"
UNPROVEN = "unproven launch identity"
UNCERTAIN = "resource identity uncertain"
UNREAD = "a process that may use it cannot be read"
LOGIN_HELPERS = frozenset({"(sd-pam)", "ssh-agent"})


class Users:
    """What the processes of one snapshot hold, read once and only when a folder needs it."""

    def __init__(self, snap: Snapshot, proc: Path) -> None:
        self.snap, self.proc = snap, proc

    @cached_property
    def live(self) -> list[Path]:
        return homes.live_homes(self.proc)

    @cached_property
    def references(self) -> list[str]:
        return references(self.snap, self.proc)

    @cached_property
    def unread_since(self) -> float:
        """When the youngest process of this user whose environment cannot be read started."""
        booted, ticks = self.snap.now - self.snap.uptime, os.sysconf("SC_CLK_TCK")
        return max(
            (booted + row.start_time / ticks for row in self.snap.table.values() if self._unread(row)), default=0
        )

    def _unread(self, row: Process) -> bool:
        entry = self.proc / str(row.pid)
        if row.state == "Z" or row.comm in LOGIN_HELPERS:
            return False
        try:
            (entry / "environ").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            return False
        except OSError:
            try:
                return entry.stat().st_uid == os.getuid()
            except OSError:
                return False
        return False


def is_folder(record: dict[str, Any]) -> bool:
    policy = POLICIES.get(record.get("kind", ""))
    return policy is not None and policy.resource == "directory"


def _identity(record: dict[str, Any]) -> tuple[Path, int, int] | None:
    value = record.get("identity")
    found = cast("dict[str, Any]", value) if isinstance(value, dict) else {}
    path, device, inode = found.get("path"), found.get("device"), found.get("inode")
    if not isinstance(path, str) or not Path(path).is_absolute() or type(device) is not int or type(inode) is not int:
        return None
    return Path(path), device, inode


def kept_because(record: dict[str, Any], users: Users) -> str:
    """Why the folder stays, or an empty text when nothing uses it."""
    identity = _identity(record)
    if record.get("error") or identity is None:
        return UNPROVEN
    path, device, inode = identity
    try:
        info = path.lstat()
    except FileNotFoundError:
        return FOLDER_GONE
    except OSError:
        return UNCERTAIN
    if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != (device, inode):
        return CHANGED
    if why := homes.in_use(path, users.live):
        return why
    if any(reference.startswith(f"{path}/") for reference in users.references):
        return "a process works in it"
    created = record.get("created_at")
    if not isinstance(created, (int, float)) or users.unread_since >= created:
        return UNREAD
    return ""


def plan_folder(record: dict[str, Any], users: Users, home: Path, act: bool) -> tuple[str, str]:
    why = kept_because(record, users)
    since, now = record.get("orphaned_at"), users.snap.now
    if why:
        if since is not None and why != UNREAD:
            record.pop("orphaned_at")
            atomic(record_path(home, record["id"]), record)
        return "keep", why
    if not isinstance(since, (int, float)) or not math.isfinite(since) or since > now:
        record["orphaned_at"] = now
        atomic(record_path(home, record["id"]), record)
        return "keep", WAITS
    policy = POLICIES[record["kind"]]
    if now - since < policy.grace_seconds:
        return "keep", WAITS
    return ("remove" if act and policy.ends else "would remove"), UNUSED


def remove_folder(record: dict[str, Any], snap: Snapshot, proc: Path) -> str:
    """Remove the folder unless something took it since the plan; why it stayed, or an empty text."""
    if why := kept_because(record, Users(snap, proc)):
        return why
    homes.discard(Path(record["identity"]["path"]))
    return ""


def folder_registry(home: Path) -> Path:
    return homes.records(home / "profiles")


def unrecorded(home: Path, records: list[dict[str, Any]]) -> list[str]:
    known = {str(identity[0]) for record in records if is_folder(record) and (identity := _identity(record))}
    found = (home / "profiles" / homes.HOMES).glob("*/*")
    own = (path for path in found if path.is_dir() and not path.is_symlink())
    return sorted(str(path) for path in own if str(path.resolve()) not in known)
