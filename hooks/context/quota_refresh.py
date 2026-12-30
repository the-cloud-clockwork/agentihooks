"""Tell a session once that its quota was refreshed, so no older quota warning in its conversation misleads it.

Each quota message records here its account, window, percent used and the level that caused it, in a file per session
on this machine. A later live reading of that account below both is a refresh, also one made by hand that keeps the
reset date. The file outlives the session's end, because a resumed conversation still carries the message.
"""

import json
import logging
import os
import time
import uuid
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, cast

from hooks.compat import fcntl
from hooks.context import quota_usage

if TYPE_CHECKING:
    from scripts.inbox.store import Item

KEEP_S = 30 * 86400
LABELS = {"five_hour": "5-hour", "seven_day": "7-day", "fable": "Fable"}
ORDER = "quota:"
Windows = Mapping[str, tuple[float, float]]


class Told(TypedDict):
    account: str
    used: float
    level: float
    at: float


def _folder() -> Path:
    return quota_usage.AGENTIHOOKS_HOME / "quota_policy"


def _path(session_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in session_id)
    return _folder() / f"{safe}.told"


def _parsed(text: str) -> dict[str, Told]:
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    rows = cast("dict[str, Any]", data) if isinstance(data, dict) else {}
    return {name: cast("Told", row) for name, row in rows.items() if isinstance(row, dict)}


@contextmanager
def _record(session_id: str) -> Generator[dict[str, Told]]:
    """The session's record, held alone and written back when it changed."""
    path = _path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.seek(0)
        rows = _parsed(handle.read())
        before = json.dumps(rows)
        yield rows
        if json.dumps(rows) != before:
            handle.seek(0)
            handle.truncate(0)
            handle.write(json.dumps(rows))


def _target() -> str:
    return os.environ.get("AGENTIHOOKS_TARGET", "claude")


def _account(target: str) -> str:
    from hooks.context.account_sessions import agent_pid, session_account

    return session_account(agent_pid()) if target == "codex" else quota_usage.reading_account(os.environ)


def told(session_id: str, windows: Windows, at: float, target: str | None = None) -> None:
    """Record that this session got a quota message at ``at``: per window the percent used and the level behind it.

    The lowest level told holds, because a fall from the handoff line still leaves an earlier notice true."""
    if not session_id or not windows:
        return
    try:
        account = _account(target or _target())
        with _record(session_id) as rows:
            for name, (used, level) in windows.items():
                row, last = Told(account=account, used=used, level=level, at=at), rows.get(name)
                if last and last["account"] == account:
                    kept = last if last["at"] > at or last["used"] == used else row
                    row = Told(account=account, used=kept["used"], level=min(level, last["level"]), at=kept["at"])
                rows[name] = row
    except OSError as error:
        logging.getLogger(__name__).warning("quota message record failed: %s", error)


def order_ref(windows: Windows) -> str:
    """The reference of a swarm quota item. It is unique, because an item whose reference was shown before is closed."""
    return f"{ORDER}{uuid.uuid4().hex[:8]}:{json.dumps(windows)}"


def order_windows(ref: str) -> dict[str, tuple[float, float]]:
    if not ref.startswith(ORDER):
        return {}
    return {name: (used, level) for name, (used, level) in json.loads(ref.split(":", 2)[2]).items()}


def shown(session_id: str, items: "Iterable[Item]") -> None:
    """Record the swarm's quota items among those this session was shown."""
    for item in items:
        if item.sender == "swarm":
            told(session_id, order_windows(item.ref), item.created_at / 1000)


def _codex_readings(session_id: str, account: str) -> dict[str, tuple[float, float]]:
    from scripts import codex_usage, session_bands
    from scripts.codex_quota import session_quota

    found = [session_quota(dict(os.environ), session_id), codex_usage.cached().get(account)]
    quotas = [quota for quota in found if quota is not None and session_bands.fresh(quota.observed_at, time.time())]
    if not quotas:
        return {}
    newest = max(quotas, key=lambda quota: quota.observed_at)
    windows = {"five_hour": newest.five_hour.used, "seven_day": newest.seven_day.used}
    return {name: (newest.observed_at, used) for name, used in windows.items() if used is not None}


def _readings(session_id: str, target: str, account: str) -> dict[str, tuple[float, float]]:
    """When each window of ``account`` was last measured, and the percent used."""
    if target == "codex":
        return _codex_readings(session_id, account)
    readings = dict[str, tuple[float, float]]()
    found = quota_usage.live_reading(session_id)
    if found is not None and found[1] == account:
        for name in ("five_hour", "seven_day"):
            used = cast("dict[str, Any]", found[2].get(name) or {}).get("used_percentage")
            if isinstance(used, (int, float)):
                readings[name] = (found[0], float(used))
    fable = quota_usage.fable_reading(account)
    return {**readings, "fable": fable} if fable else readings


def _lifted(rows: dict[str, Told], readings: dict[str, tuple[float, float]], account: str) -> list[str]:
    found = list[str]()
    for name, (at, used) in readings.items():
        row = rows.get(name)
        if row and at > row["at"] and used < row["level"] and (row["account"] != account or used < row["used"]):
            found.append(name)
    return found


def notice(session_id: str, target: str | None = None) -> str | None:
    """The one message a session gets when a live reading shows that the quota of a warning was refreshed, or that it
    now runs on an account with more room than the one the warning was about."""
    path = _path(session_id)
    if not session_id or not path.exists() or not _parsed(path.read_text(encoding="utf-8")):
        return None
    target = target or _target()
    account = _account(target)
    readings = _readings(session_id, target, account)
    with _record(session_id) as rows:
        lifted = _lifted(rows, readings, account)
        moved = any(rows[name]["account"] != account for name in lifted)
        for name in lifted:
            del rows[name]
        held = bool(rows)
    if not lifted:
        return None
    for name in lifted:
        (_folder() / "warned" / f"codex-{account}-{LABELS[name]}").unlink(missing_ok=True)
    left = " and ".join(f"{100 - readings[name][1]:.0f}% of its {LABELS[name]} quota" for name in lifted)
    who = f"account {account}" if account else "this login"
    head = f"QUOTA CHANGED: this session now runs on {who}, which has" if moved else f"QUOTA REFRESHED: {who} now has"
    rest = " about that window." if held else ". A handoff ordered for quota and not yet given is withdrawn."
    return f"{head} {left} left. Ignore every earlier quota warning{rest}"


def sweep(now: float) -> None:
    """Drop the records of sessions whose last quota message is older than any quota window."""
    for folder in (_folder(), _folder().parent / "quota_usage"):
        for pattern in ("*.told", "*.seen", "*.band"):
            for path in folder.glob(pattern):
                if now - path.stat().st_mtime > KEEP_S:
                    path.unlink(missing_ok=True)
