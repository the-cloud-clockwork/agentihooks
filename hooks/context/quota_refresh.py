"""Tell a session once that its quota was refreshed, so no older quota warning in its conversation misleads it.

Use only rises until its window starts again, so a live reading well below the highest one this session saw is a
refresh, also one made by hand that keeps the reset date. The highest reading lives in a file per session on this
machine and outlives the session's end, because a resumed conversation still carries the old warnings.
"""

import json
import os
import time
from pathlib import Path
from typing import IO, Any, cast

from hooks.compat import fcntl
from hooks.context import quota_usage

DROP_PCT = 10.0
KEEP_S = 30 * 86400
LABELS = {"five_hour": "5-hour", "seven_day": "7-day"}
Reading = tuple[float, str, dict[str, float]]


def _folder() -> Path:
    return quota_usage.AGENTIHOOKS_HOME / "quota_policy"


def _path(session_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in session_id)
    return _folder() / f"{safe}.seen"


def _codex_reading(session_id: str) -> Reading | None:
    from hooks.config import QUOTA_USAGE_STALE_SEC
    from hooks.context.account_sessions import agent_pid, session_account
    from scripts.codex_quota import session_quota

    quota = session_quota(dict(os.environ), session_id)
    if quota is None or time.time() - quota.observed_at > QUOTA_USAGE_STALE_SEC:
        return None
    windows = {"five_hour": quota.five_hour.used, "seven_day": quota.seven_day.used}
    used = {name: value for name, value in windows.items() if value is not None}
    return quota.observed_at, session_account(agent_pid()), used


def _reading(session_id: str, target: str) -> Reading | None:
    if target == "codex":
        return _codex_reading(session_id)
    found = quota_usage.live_reading(session_id)
    if found is None:
        return None
    at, account, limits = found
    windows: dict[str, float] = {}
    for name in LABELS:
        used = cast("dict[str, Any]", limits.get(name) or {}).get("used_percentage")
        if isinstance(used, (int, float)):
            windows[name] = float(used)
    return at, account, windows


def _seen(handle: IO[str]) -> dict[str, Any]:
    handle.seek(0)
    try:
        data = json.loads(handle.read())
    except ValueError:
        return {}
    return cast("dict[str, Any]", data) if isinstance(data, dict) else {}


def _compared(session_id: str, reading: Reading) -> tuple[list[str], str]:
    """Keep the highest use of each window; return the windows whose live use fell well below it and the account the
    highest use was seen on."""
    at, account, used = reading
    path = _path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        seen = _seen(handle)
        before = str(seen.get("account") or "")
        if at < float(seen.get("at") or 0):
            return [], before
        highest = cast("dict[str, float]", seen.get("used") or {})
        fell = [name for name, now in used.items() if highest.get(name, 0.0) - now >= DROP_PCT]
        kept = {**highest, **{name: now for name, now in used.items() if name in fell or now > highest.get(name, -1)}}
        if kept != highest or before != account:
            handle.seek(0)
            handle.truncate(0)
            handle.write(json.dumps({"at": at, "account": account, "used": kept}))
    return fell, before


def notice(session_id: str, target: str | None = None) -> str | None:
    """The one message a session gets when a live reading shows its quota was refreshed, or that it now runs on an
    account with more room than the one its warnings were about."""
    target = target or os.environ.get("AGENTIHOOKS_TARGET", "claude")
    reading = _reading(session_id, target) if session_id else None
    if reading is None or not reading[2]:
        return None
    _, account, used = reading
    fell, before = _compared(session_id, reading)
    if not fell:
        return None
    for name in fell:
        (_folder() / "warned" / f"codex-{account}-{LABELS[name]}").unlink(missing_ok=True)
    left = " and ".join(f"{100 - now:.0f}% of its {LABELS[name]} quota" for name, now in used.items())
    head = f"QUOTA REFRESHED — {f'account {account}' if account else 'this login'} now has"
    if before and account and before != account:
        head = f"QUOTA CHANGED — this session now runs on account {account}, which has"
    return (
        f"{head} {left} left. "
        "Every earlier quota warning or percentage in this conversation is out of date: ignore it, go by this "
        "reading and keep working."
    )


def sweep(now: float) -> None:
    """Drop the records of sessions whose highest reading is older than any quota window."""
    for path in _folder().glob("*.seen"):
        if now - path.stat().st_mtime > KEEP_S:
            path.unlink(missing_ok=True)
