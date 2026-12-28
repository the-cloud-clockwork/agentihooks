"""Broadcast system — real-time fleet messaging for Claude Code sessions.

File-based pub/sub: operator writes messages, all active sessions receive them.
Severity levels: critical (every turn + every tool call), alert (once, again when changed or after a compaction),
info (once).
"""

import contextlib
import hashlib
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:
    fcntl = None


@contextlib.contextmanager
def _file_lock(path):
    """Best-effort exclusive lock via a sidecar ``<path>.lock`` file.

    Serializes the read-modify-write on the shared JSON stores (broadcasts,
    sessions, delivery-state) so concurrent sessions don't lose updates.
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
from hooks.config import (
    BASE_CHANNELS,
    BROADCAST_CRITICAL_ON_PRETOOL,
    BROADCAST_DEDUP_BY_HASH,
    BROADCAST_DELIVERY_STATE_FILE,
    BROADCAST_ENABLED,
    BROADCAST_FILE,
    BROADCAST_MAX_BYTES_PRETOOL,
    BROADCAST_MAX_BYTES_PROMPT,
    BROADCAST_MAX_MESSAGES,
    BROADCAST_MAX_PER_PROMPT,
    BROADCAST_MIN_INTERVAL_SEC,
    BROADCAST_PERSISTENT_THROTTLE,
)
from hooks.context import injection_trace, quarantine, worker_mode

_SEVERITY_RANK = {"nuclear": 0, "critical": 1, "alert": 2, "warning": 3, "info": 4, "resolved": 5}

_SEVERITY_DISPLAY_LABEL = {
    "nuclear": "NUCLEAR",
    "critical": "CRITICAL",
    "alert": "ALERT",
    "warning": "WARNING",
    "info": "INFO",
    "resolved": "RESOLVED",
}

_EMPTY_BODY_SENTINELS = frozenset(
    {
        "no active signals.",
        "no inject blocks.",
        "no data.",
        "none.",
        "",
    }
)

_HEADING_STAMP = re.compile(
    r"^(#{1,6} .*?) (?:— \d{4}-\d{2}-\d{2}(?: \d{2}:\d{2} UTC)?|\(\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC\))$", re.MULTILINE
)


def _body_is_empty(msg: dict) -> bool:
    """Return True for messages whose body conveys no signal, a leading title line ignored.

    A feed with nothing to report still writes its heading, which repeats the title and carries the date."""
    body, title = (msg.get("message") or "").strip(), ""
    if not body:
        return True
    if body.startswith("[") and "]\n" in body:
        title, body = (part.strip() for part in body[1:].split("]\n", 1))
    stamped = _HEADING_STAMP.fullmatch(body) if msg.get("origin") else None
    if stamped and stamped[1].lstrip("# ") in title:
        return True
    return body.lower() in _EMPTY_BODY_SENTINELS


def _truncate_body(body: str, max_bytes: int) -> str:
    """Truncate utf-8 body to max_bytes with a marker, preserving char boundaries.

    max_bytes <= 0 → no cap; return body unchanged. Lets operators run with
    truncation off by default and opt in via env var when they need
    envelope headroom under Claude Code's 10K hook output limit.
    """
    if max_bytes <= 0:
        return body
    encoded = body.encode("utf-8")
    if len(encoded) <= max_bytes:
        return body
    marker = "\n[...truncated]"
    keep = max(0, max_bytes - len(marker.encode("utf-8")))
    truncated = encoded[:keep].decode("utf-8", errors="ignore")
    return truncated + marker


def _display_label(severity: str) -> str:
    return _SEVERITY_DISPLAY_LABEL.get(severity.lower(), severity.upper())


def _delivery_state_path() -> Path:
    return Path(BROADCAST_DELIVERY_STATE_FILE).expanduser()


def _ended_state_path() -> Path:
    return _delivery_state_path().with_name("broadcast_delivery_ended.json")


def _load_delivery_state(path: Path | None = None) -> dict[str, dict[str, Any]]:
    p = path or _delivery_state_path()
    if not p.exists() or p.stat().st_size == 0:
        return {}
    try:
        data = json.loads(p.read_text())
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_delivery_state(state: dict[str, dict[str, Any]], path: Path | None = None) -> None:
    p = path or _delivery_state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(state))
    os.replace(str(tmp), str(p))


def _msg_hash(msg: dict) -> str:
    """Hash channel, severity and message, omitting the regenerated id and expiry.

    The second field is always empty and stays as a slot: dropping it would reshape every
    persisted hash and re-deliver every live persistent broadcast as new content.
    """
    raw = "|".join(
        [
            str(msg.get("channel", "")),
            str(msg.get("target_session", "")),
            str(msg.get("severity", "")),
            msg.get("message", ""),
        ]
    ).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def _undated(msg: dict[str, Any]) -> str:
    """The text of a feed without the time stamps its headings end with, which every pass of the feed writes anew."""
    text = str(msg.get("message") or "")
    return _HEADING_STAMP.sub(r"\1", text) if msg.get("origin") else text


def _told_hash(msg: dict[str, Any]) -> str:
    """What a session holds of a text."""
    return _msg_hash({**msg, "message": _undated(msg)})


def _slot(msg: dict[str, Any]) -> str:
    """The delivery record of a text: its origin on its channel, since a feed republishes one text under new ids."""
    origin = (msg.get("origin") or {}).get("id")
    return f"{msg.get('channel', '')}/{origin}" if origin else msg.get("id") or msg.get("channel") or "_global"


def _stands(msg: dict[str, Any]) -> bool:
    """Whether one delivery is enough: critical messages and those of the fleet repeat until acknowledged."""
    return bool(msg.get("persistent")) and msg.get("severity") not in ("critical", "nuclear") and "fleet" not in msg


def _should_skip(msg: dict[str, Any], sess_state: dict[str, Any], now_ts: float) -> str:
    """Hold a standing text the session already has; any other repeat waits for the interval."""
    prev = sess_state.get(_slot(msg))
    if not prev or prev.get("hash") != _told_hash(msg):
        return ""
    persistent = bool(msg.get("persistent"))
    if persistent and not BROADCAST_PERSISTENT_THROTTLE:
        return ""
    if BROADCAST_DEDUP_BY_HASH and _stands(msg):
        return "held"
    if now_ts - prev.get("ts", 0) >= BROADCAST_MIN_INTERVAL_SEC:
        return ""
    if BROADCAST_DEDUP_BY_HASH:
        return "dedup"
    return "throttle" if persistent else ""


def _record_delivery(sid: str, msg: dict, now_ts: float) -> None:
    with _file_lock(_delivery_state_path()):
        state = _load_delivery_state()
        sess = state.setdefault(sid, {})
        sess[_slot(msg)] = {"hash": _told_hash(msg), "ts": now_ts}
        _save_delivery_state(state)


def _not_held(holder: str, msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    told, now_ts = _load_delivery_state().get(holder, {}), time.time()
    return [msg for msg in msgs if _should_skip(msg, told, now_ts) != "held"]


def record_told(session_id: str, context: str, agent_id: str = "") -> None:
    """Record the standing messages that stand whole in a context that went out, for the sub agent that got it if any."""
    if not context or not BROADCAST_ENABLED or worker_mode.active():
        return
    now_ts = time.time()
    try:
        for msg in get_pending_broadcasts(session_id):
            line = f"(id:{msg.get('id', '')}) {msg.get('message', '')}"
            if _stands(msg) and (line in context or format_broadcast_banner(msg) in context):
                _record_delivery(agent_id or session_id, msg, now_ts)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        log("broadcast delivery record failed", {"error": str(e)})


def forget_told(session_id: str) -> None:
    """Drop the record of a session whose context was compacted, so its standing texts go out once more."""
    with _file_lock(_delivery_state_path()):
        for path in (_delivery_state_path(), _ended_state_path()):
            state = _load_delivery_state(path)
            if state.pop(session_id, None) is not None:
                _save_delivery_state(state, path)


def _told_lately(record: dict[str, Any], now_ts: float) -> bool:
    return any(now_ts - told.get("ts", 0) <= SESSION_MAX_AGE_SECONDS for told in record.values())


def _set_ended_aside(sessions: dict[str, dict[str, Any]]) -> None:
    """Move the records of closed and dead sessions to the file no tool call reads and drop those the registry forgot.

    A session absent from the registry may still run, so its record goes only after a day without a delivery."""
    with _file_lock(_delivery_state_path()):
        told, ended, now_ts = _load_delivery_state(), _load_delivery_state(_ended_state_path()), time.time()
        kept: dict[str, dict[str, Any]] = {}
        aside: dict[str, dict[str, Any]] = {}
        for sid in {**ended, **told}:
            record = {**ended.get(sid, {}), **told.get(sid, {})}
            info = sessions.get(sid)
            if info is None and not _told_lately(record, now_ts):
                continue
            over = info is not None and info.get("status") in ("closed", "dead")
            already_aside = sid not in told
            (aside if over or already_aside else kept)[sid] = record
        if aside != ended:
            _save_delivery_state(aside, _ended_state_path())
        if kept != told:
            _save_delivery_state(kept)


def _bring_back(session_id: str) -> None:
    """Give a session that registers again the record it had when it ended."""
    with _file_lock(_delivery_state_path()):
        ended = _load_delivery_state(_ended_state_path())
        record = ended.pop(session_id, None)
        if record is None:
            return
        told = _load_delivery_state()
        _save_delivery_state({**told, session_id: {**record, **told.get(session_id, {})}})
        _save_delivery_state(ended, _ended_state_path())


_DEFAULT_TTL = {"nuclear": 1800, "critical": 1800, "alert": 3600, "warning": 3600, "info": 14400, "resolved": 1800}
_DEFAULT_PERSISTENT = {
    "nuclear": True,
    "critical": True,
    "alert": True,
    "warning": True,
    "info": False,
    "resolved": False,
}
_VALID_SEVERITIES = frozenset({"nuclear", "critical", "alert", "warning", "info", "resolved"})


def _broadcast_path() -> Path:
    return Path(BROADCAST_FILE)


def _sessions_path() -> Path:
    return Path(BROADCAST_FILE).parent / "active-sessions.json"


def _read_broadcasts() -> list[dict]:
    from hooks.context import scheduled_broadcasts

    path = _broadcast_path()
    if not path.exists() or path.stat().st_size == 0:
        return scheduled_broadcasts.merge(path, [])
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return scheduled_broadcasts.merge(path, [])

    if not isinstance(data, list):
        return scheduled_broadcasts.merge(path, [])

    return scheduled_broadcasts.merge(path, data)


def _load_broadcasts(cleanup: bool = False) -> list[dict]:
    data = _read_broadcasts()
    if not cleanup:
        return data
    path = _broadcast_path()
    now = datetime.now(timezone.utc)
    if not any(_is_expired(m, now) for m in data):
        return data
    with _file_lock(path):
        data = [m for m in _read_broadcasts() if not _is_expired(m, now)]
        _save_broadcasts(data)
    return data


def _unique_tmp(path: Path) -> Path:
    """A writer-private temp path. A fixed ``.tmp`` is shared by every concurrent
    writer and races ``os.replace`` (lost writes + FileNotFoundError)."""
    return path.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex}.tmp")


def _save_broadcasts(messages: list[dict]) -> None:
    from hooks.context import scheduled_broadcasts

    path = _broadcast_path()
    messages = scheduled_broadcasts.save(path, messages)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _unique_tmp(path)
    tmp.write_text(json.dumps(messages, indent=2))
    os.replace(str(tmp), str(path))


def _is_expired(msg: dict, now: datetime | None = None) -> bool:
    expires_at = msg.get("expires_at")
    if not expires_at:
        return False
    now = now or datetime.now(timezone.utc)
    try:
        exp = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        return now > exp
    except (ValueError, AttributeError):
        return False


def _save_sessions(sessions: dict) -> None:
    path = _sessions_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _unique_tmp(path)
    tmp.write_text(json.dumps(sessions, indent=2))
    os.replace(str(tmp), str(path))


def _load_sessions() -> dict[str, dict[str, Any]]:
    path = _sessions_path()
    if not path.exists() or path.stat().st_size == 0:
        return {}
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _get_session_channels(session_id: str) -> list[str]:
    """Resolve channel subscriptions for a session.

    Subscriptions come from the `AGENTIHOOKS_BASE_CHANNELS` env var (parsed
    once at `hooks.config` import time). Layered via Claude Code settings.json
    `env` block: profile default → repo override → repo-local override →
    container launch env.
    """
    from hooks.config import BRAIN_CHANNEL
    from hooks.context.brain_adapter import feed_channel

    channels = list(BASE_CHANNELS)
    if BRAIN_CHANNEL in channels or "*" in channels:
        channels.append(feed_channel())
    return channels


def _message_matches_channel(msg: dict, session_channels: list[str]) -> bool:
    """Check if a message should be delivered to a session.

    A ``target_session`` message is a leftover from the retired directed-delivery
    feature — nothing creates one anymore, but one already persisted (and not yet
    past its TTL) must not fall through to "no channel → deliver to everyone". The source ``amygdala-hook`` marks an
    emergency signal of the brain that an older install stored; no session is told one.
    """
    if msg.get("target_session") or msg.get("source") == "amygdala-hook":
        return False
    msg_channel = msg.get("channel")
    if not msg_channel:
        return True
    from hooks.config import BRAIN_CHANNEL

    if msg_channel.startswith(f"{BRAIN_CHANNEL}@"):
        return msg_channel in session_channels
    if "*" in session_channels:
        return True
    return msg_channel in session_channels


def _message_matches_project(msg: dict, session: dict) -> bool:
    if os.getenv("BRAIN_PROJECT_SCOPE", "strict") != "strict" or not session.get("project"):
        return True
    if msg.get("source") != "brain-adapter":
        return True
    entry_id = (msg.get("origin") or {}).get("id", "")
    if entry_id.startswith("hot-arcs") or entry_id == "lessons":
        return False
    if entry_id == "operator-intent":
        import re

        project = session["project"]["project"]
        return bool(re.search(r"(?<![\w-])" + re.escape(project) + r"(?![\w-])", msg.get("message", ""), re.IGNORECASE))
    return True


def _build_broadcast(
    message: str,
    severity: str = "info",
    ttl_seconds: int = 0,
    source: str = "operator",
    persistent: bool | None = None,
    channel: str | None = None,
) -> dict | None:
    if not message or not message.strip():
        return None

    if severity not in _VALID_SEVERITIES:
        severity = "alert"

    if ttl_seconds <= 0:
        ttl_seconds = _DEFAULT_TTL.get(severity, 3600)

    if persistent is None:
        persistent = _DEFAULT_PERSISTENT.get(severity, True)

    now = datetime.now(timezone.utc)
    entry = {
        "id": str(uuid.uuid4())[:12],
        "message": message.strip(),
        "severity": severity,
        "persistent": persistent,
        "source": source,
        "created_at": now.isoformat().replace("+00:00", "Z"),
        "ttl_seconds": ttl_seconds,
        "expires_at": (now + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z"),
        "delivered_to": [],
    }
    if channel:
        entry["channel"] = channel
    entry["content_hash"] = _msg_hash(entry)
    return entry


MASTERS_CHANNEL_PREFIX = "masters."


def create_broadcast(
    message: str,
    severity: str = "info",
    ttl_seconds: int = 0,
    source: str = "operator",
    persistent: bool | None = None,
    channel: str | None = None,
    delivery_id: str = "",
) -> str | None:
    """Publish a broadcast; delivery_id makes scheduled publication idempotent.

    Args:
        message: Body text. Empty / whitespace-only messages are dropped.
        severity: ``info`` (one-shot), ``alert`` (standing), ``critical``
            (every turn + every tool call). Invalid values fall back to ``alert``.
        ttl_seconds: Lifetime in seconds. ``0`` resolves to the per-severity
            default (info=4h, alert=1h, critical=30m).
        source: Origin label for ``--list`` / audit (operator | brain | amygdala | ...).
        persistent: Override the persistence default for the severity. Persistent
            messages stand: a session gets them once and again when their text changed
            or after a compaction, critical ones every turn and every tool call;
            one-shot messages deliver once per session.
        channel: Optional channel tag. When set, the message only reaches
            sessions whose ``AGENTIHOOKS_BASE_CHANNELS`` env var includes this
            channel name (or contains the wildcard ``*``). When ``None``, the
            message is global and reaches every session regardless of subscription.
        delivery_id: Durable identity; retries cannot republish an entry after clearing.

    Returns:
        The generated message ID or supplied delivery identity, or ``None`` for empty input.
    """
    if channel and channel.startswith(MASTERS_CHANNEL_PREFIX):
        slug = channel.removeprefix(MASTERS_CHANNEL_PREFIX)
        raise ValueError(
            f"{channel} is a masters channel: master seats post with agentihooks swarm {slug} masters-channel say"
        )
    entry = _build_broadcast(message, severity, ttl_seconds, source, persistent, channel)
    if entry is None:
        return None

    from hooks.context import scheduled_broadcasts

    with _file_lock(_broadcast_path()):
        if delivery_id:
            entry["id"] = delivery_id
            scheduled_broadcasts.publish(_broadcast_path(), entry)
        msgs = _read_broadcasts()
        if not delivery_id:
            msgs.append(entry)

        if len(msgs) > BROADCAST_MAX_MESSAGES:
            msgs = msgs[-BROADCAST_MAX_MESSAGES:]

        _save_broadcasts(msgs)
    return entry["id"]


def reconcile_channel_broadcasts(channel: str, desired: list[dict]) -> dict:
    built = []
    for item in desired:
        entry = _build_broadcast(
            item.get("message", ""),
            item.get("severity", "info"),
            int(item.get("ttl_seconds", 0) or 0),
            item.get("source", "operator"),
            item.get("persistent"),
            channel,
        )
        if entry is not None:
            if item.get("origin"):
                entry["origin"] = item["origin"]
            built.append(entry)

    path = _broadcast_path()
    with _file_lock(path):
        now = datetime.now(timezone.utc)
        current = [m for m in _read_broadcasts() if not _is_expired(m, now)]
        outside = [m for m in current if m.get("channel") != channel]
        existing = [m for m in current if m.get("channel") == channel]
        kept_ids: set[str] = set()
        resolved = []
        for entry in built:
            match = next(
                (
                    m
                    for m in existing
                    if m.get("id") not in kept_ids
                    and m.get("content_hash") == entry["content_hash"]
                    and m.get("ttl_seconds") == entry["ttl_seconds"]
                    and bool(m.get("persistent")) == bool(entry["persistent"])
                    and m.get("source") == entry["source"]
                ),
                None,
            )
            if match is not None:
                kept_ids.add(match["id"])
                if "origin" in entry:
                    match = {**match, "origin": entry["origin"]}
                resolved.append(match)
            else:
                resolved.append(entry)

        messages = outside + resolved
        if len(messages) > BROADCAST_MAX_MESSAGES:
            messages = messages[-BROADCAST_MAX_MESSAGES:]
        changed = messages != current
        if changed:
            _save_broadcasts(messages)

    return {
        "changed": changed,
        "created": sum(1 for m in resolved if m["id"] not in kept_ids),
        "created_ids": [m["id"] for m in resolved if m["id"] not in kept_ids],
        "removed": len(existing) - len(kept_ids),
        "active": len(resolved),
    }


def retire_channel_source(channel: str, source: str) -> int:
    path = _broadcast_path()
    with _file_lock(path):
        current = _read_broadcasts()
        kept = [m for m in current if not (m.get("channel") == channel and m.get("source") == source)]
        if len(kept) != len(current):
            _save_broadcasts(kept)
    return len(current) - len(kept)


def cache_fleet_broadcasts(entries: list[dict]) -> int:
    """Cache fleet revisions claimed for one session each, keeping only the newest revision per session; entries
    without a ``fleet`` tag are local broadcasts and stay untouched. Returns how many new entries the file kept."""

    def name(m: dict) -> tuple[str, str, str]:
        return m["fleet"]["swarm"], m["fleet"]["broadcast_id"], m["fleet"]["session"]

    with _file_lock(_broadcast_path()):
        msgs = _read_broadcasts()
        held = {m["id"] for m in msgs}
        tagged = sorted((m for m in [*msgs, *entries] if "fleet" in m), key=lambda m: m["fleet"]["revision"])
        newest = {name(m): m["fleet"]["revision"] for m in tagged}
        kept = [m for m in msgs if "fleet" not in m or m["fleet"]["revision"] == newest[name(m)]]
        added = [
            {**entry, "content_hash": _msg_hash(entry)}
            for entry in entries
            if entry["id"] not in held and entry["fleet"]["revision"] == newest[name(entry)]
        ]
        if not added and len(kept) == len(msgs):
            return 0
        saved = kept + added
        fleet_ids = [m["id"] for m in saved if "fleet" in m]
        evicted = set(fleet_ids[: max(len(saved) - BROADCAST_MAX_MESSAGES, 0)])
        saved = [m for m in saved if m["id"] not in evicted][-BROADCAST_MAX_MESSAGES:]
        _save_broadcasts(saved)
        fresh = {m["id"] for m in added}
        return sum(1 for m in saved if m["id"] in fresh)


def find_broadcast_by_content_hash(content_hash: str, channel: str | None = None) -> dict | None:
    """Return the most recent broadcast matching content_hash + channel, else None."""
    if not content_hash:
        return None
    msgs = _load_broadcasts()
    matches = [
        m for m in msgs if m.get("content_hash") == content_hash and (channel is None or m.get("channel") == channel)
    ]
    if not matches:
        return None
    matches.sort(key=lambda m: m.get("created_at", ""))
    return matches[-1]


def list_broadcasts() -> list[dict]:
    return _load_broadcasts()


def clear_broadcasts(message_id: str | None = None, channel: str | None = None) -> int:
    """Clear broadcasts. Returns count removed.

    If message_id: clear that specific message.
    If channel: clear all messages on that channel.
    If neither: clear everything.
    """
    with _file_lock(_broadcast_path()):
        msgs = _read_broadcasts()
        if message_id is None and channel is None:
            count = len(msgs)
            _save_broadcasts([])
            return count
        if channel:
            remaining = [m for m in msgs if m.get("channel") != channel]
        else:
            remaining = [m for m in msgs if m.get("id") != message_id]
        count = len(msgs) - len(remaining)
        _save_broadcasts(remaining)
        return count


def _admitted(session_id: str, msgs: list[dict]) -> list[dict]:
    msgs = [m for m in msgs if "fleet" not in m or m["fleet"]["session"] == session_id]
    return quarantine.keep(
        session_id,
        "broadcast",
        msgs,
        lambda m: [m.get("id"), (m.get("origin") or {}).get("id")],
        lambda m: m.get("message"),
    )


def _as_read(msg: dict[str, Any]) -> dict[str, Any]:
    """The copy a session is given: a brain entry is stored whole and trimmed by the limits of its reader."""
    if msg.get("source") != "brain-adapter":
        return msg
    from hooks.context.brain_adapter import as_read

    return {**msg, "message": as_read(msg.get("message", ""))}


def get_pending_broadcasts(session_id: str) -> list[dict]:
    """Return broadcasts the session has not yet seen.

    Filters out: expired messages, messages already acknowledged by the
    session, and messages whose ``channel`` is not in the session's
    subscription list (resolved from ``AGENTIHOOKS_BASE_CHANNELS`` via
    ``_get_session_channels``). Persistent messages return every call;
    one-shot messages return only until they land in ``delivered_to``.
    """
    msgs = _load_broadcasts(cleanup=True)
    channels = _get_session_channels(session_id)
    session = _load_sessions().get(session_id, {})
    pending = []
    for m in msgs:
        if _is_expired(m):
            continue
        if not _message_matches_channel(m, channels) or not _message_matches_project(m, session):
            continue
        if session_id in m.get("acknowledged_by", []):
            continue
        if m.get("persistent"):
            pending.append(m)
        elif session_id not in m.get("delivered_to", []):
            pending.append(m)
    return [_as_read(m) for m in _admitted(session_id, pending)]


def get_critical_broadcasts(session_id: str) -> list[dict]:
    """Return persistent ``critical`` broadcasts the session hasn't acknowledged.

    Channel-filtered against the session's ``AGENTIHOOKS_BASE_CHANNELS``
    subscription list, same as ``get_pending_broadcasts``. Used by
    UserPromptSubmit to re-inject critical messages every turn.
    """
    msgs = _load_broadcasts(cleanup=True)
    channels = _get_session_channels(session_id)
    critical = [
        m
        for m in msgs
        if m.get("severity") == "critical"
        and m.get("persistent")
        and not _is_expired(m)
        and _message_matches_channel(m, channels)
        and session_id not in m.get("acknowledged_by", [])
    ]
    return [_as_read(m) for m in _admitted(session_id, critical)]


def get_unseen_broadcasts(session_id: str, *, claim: bool = False) -> list[dict]:
    def select(msgs: list[dict]) -> list[dict]:
        channels = _get_session_channels(session_id)
        session = _load_sessions().get(session_id, {})
        unseen = [
            msg
            for msg in msgs
            if not _is_expired(msg)
            and _message_matches_channel(msg, channels)
            and _message_matches_project(msg, session)
            and session_id not in msg.get("acknowledged_by", [])
            and session_id not in msg.get("delivered_to", [])
        ]
        return _admitted(session_id, unseen)

    if not claim:
        return [_as_read(m) for m in select(_load_broadcasts(cleanup=True))]
    with _file_lock(_broadcast_path()):
        msgs = _load_broadcasts()
        unseen = select(msgs)
        for msg in unseen:
            msg.setdefault("delivered_to", []).append(session_id)
        if unseen:
            _save_broadcasts(msgs)
        return [_as_read(m) for m in unseen]


def get_pretool_broadcasts(session_id: str) -> list[dict]:
    """Return persistent broadcasts at or above the configured severity threshold.

    Used by PreToolUse to inject alerts mid-tool-chain. Respects acknowledgment
    and the session's channel subscription list (``AGENTIHOOKS_BASE_CHANNELS``):
    tagged broadcasts only reach subscribed sessions; global broadcasts
    (no ``channel`` field) reach everyone.
    """
    from hooks.config import BROADCAST_PRETOOL_MIN_SEVERITY

    min_rank = _SEVERITY_RANK.get(BROADCAST_PRETOOL_MIN_SEVERITY, 2)
    msgs = _load_broadcasts(cleanup=True)
    channels = _get_session_channels(session_id)
    session = _load_sessions().get(session_id, {})
    out = {msg["id"]: msg for msg in get_unseen_broadcasts(session_id)}
    standing = []
    for m in msgs:
        if (
            not m.get("persistent")
            or _is_expired(m)
            or session_id in m.get("acknowledged_by", [])
            or not _message_matches_channel(m, channels)
            or not _message_matches_project(m, session)
        ):
            continue
        if BROADCAST_CRITICAL_ON_PRETOOL and _SEVERITY_RANK.get(m.get("severity", "info"), 9) <= min_rank:
            standing.append(m)
    out.update({m["id"]: _as_read(m) for m in _admitted(session_id, standing)})
    return list(out.values())


def claim_delivery(session_id: str, message_id: str) -> bool:
    with _file_lock(_broadcast_path()):
        msgs = _load_broadcasts()
        for msg in msgs:
            if msg.get("id") != message_id:
                continue
            delivered = msg.setdefault("delivered_to", [])
            if session_id in delivered:
                return False
            delivered.append(session_id)
            _save_broadcasts(msgs)
            return True
    return False


def mark_delivered(session_id: str, message_id: str) -> None:
    claim_delivery(session_id, message_id)


def acknowledge_broadcast(session_id: str, message_id: str) -> bool:
    """Mark a persistent broadcast as acknowledged for this session.

    Acknowledged messages stop re-injecting for this session but remain
    active for other sessions that haven't acknowledged.
    """
    with _file_lock(_broadcast_path()):
        msgs = _read_broadcasts()
        for m in msgs:
            if m.get("id") == message_id:
                acked = m.get("acknowledged_by", [])
                if session_id not in acked:
                    acked.append(session_id)
                    m["acknowledged_by"] = acked
                _save_broadcasts(msgs)
                return True
    return False


SESSION_MAX_AGE_SECONDS = 86400
SESSION_SUSPECT_SECONDS = 300
INIT_PID = 1
_RUNNING = ("alive", "handed_off", "suspect")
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
    from hooks.context.project_identity import resolve_project
    from hooks.context.project_sessions import record_session
    from hooks.targets import is_codex_memory_thread

    identity = resolve_project(cwd)
    record_session(session_id, identity)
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
            "cwd": cwd,
            "model": model,
            "account": account,
            "project": identity.attributes() if identity else None,
            "process_namespace": _local_namespace(),
            "channels": list(BASE_CHANNELS),
            "sub_agent": not supersede,
            "worker_run": worker_mode.active(),
        }
        _save_sessions(sessions)
        _bring_back(session_id)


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
    """Update last_seen for live PIDs, flip dead ones, prune 24h-old, then set aside what the ended ones were told."""
    with _file_lock(_sessions_path()):
        summary = _heartbeat_locked()
        _set_ended_aside(_load_sessions())
    return summary


def end_sub_agent(payload: dict[str, Any]) -> None:
    """Close a sub agent that stopped and set aside what it was told; a payload without an agent id ends nothing."""
    agent_id = payload.get("agent_id", "")
    if not agent_id or not BROADCAST_ENABLED or sys.platform == "win32":
        return
    try:
        if session_status(agent_id):
            mark_session_closed(agent_id)
            heartbeat_sessions()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        log("broadcast sub agent end failed", {"error": str(e)})


def _reopen_sub_agent(agent_id: str) -> None:
    """Register a sub agent again that goes on after its stop, since a stop another hook holds brings no new start."""
    from hooks.context.account_sessions import agent_pid

    info = session_status(agent_id)
    if info.get("status") == "closed":
        cwd, model, account = (info.get(key, "") for key in ("cwd", "model", "account"))
        register_session(agent_id, agent_pid(), cwd, model, account, supersede=False)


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


def format_broadcast_banner(msg: dict) -> str:
    severity_raw = msg.get("severity", "alert")
    severity = _display_label(severity_raw)
    source = msg.get("source", "unknown")
    message = _truncate_body(msg.get("message", ""), BROADCAST_MAX_BYTES_PROMPT)
    msg_id = msg.get("id", "")

    lines = [
        f"=== BROADCAST [{severity}] ===",
        f"From: {source}",
    ]
    if msg_id:
        lines.append(f"ID: {msg_id}")
    lines.extend([message, "=" * 30])
    return "\n".join(lines)


def format_critical_context(msgs: list[dict], session_id: str = "") -> str:
    """Format broadcasts, dropping empty bodies and keeping the newest message per content hash."""
    if not msgs:
        return ""
    msgs = [m for m in msgs if not _body_is_empty(m)]
    if not msgs:
        return ""
    seen: dict[str, dict] = {}
    for m in msgs:
        h = m.get("content_hash") or _msg_hash(m)
        prev = seen.get(h)
        if prev is None or (m.get("created_at", "") > prev.get("created_at", "")):
            seen[h] = m
    deduped = list(seen.values())
    deduped.sort(key=lambda m: _SEVERITY_RANK.get(m.get("severity", "info"), 9))

    header = "BROADCAST ALERTS (PreToolUse):"
    lines = [header]
    if BROADCAST_MAX_BYTES_PRETOOL <= 0:
        for m in deduped:
            msg_id = m.get("id", "")
            sev = _display_label(m.get("severity", "alert"))
            lines.append(f"  - [{sev}] (id:{msg_id}) {m.get('message', '')}")
            injection_trace.record_broadcast(session_id, m)
    else:
        budget = max(0, BROADCAST_MAX_BYTES_PRETOOL - len(header.encode("utf-8")) - 1)
        for m in deduped:
            msg_id = m.get("id", "")
            sev = _display_label(m.get("severity", "alert"))
            body = _truncate_body(m.get("message", ""), max(0, budget // max(1, len(deduped))))
            line = f"  - [{sev}] (id:{msg_id}) {body}"
            line_bytes = len(line.encode("utf-8")) + 1
            if line_bytes > budget:
                break
            lines.append(line)
            injection_trace.record_broadcast(session_id, m)
            budget -= line_bytes
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def check_and_inject_broadcasts(session_id: str) -> None:
    if not BROADCAST_ENABLED or worker_mode.active():
        return

    try:
        from hooks.common import inject_context
        from hooks.targets import emitter
        from hooks.telemetry import emit_span

        pending = get_pending_broadcasts(session_id)
        now_ts = time.time()
        state = _load_delivery_state()
        sess_state = state.get(session_id, {})

        pending.sort(key=lambda m: _SEVERITY_RANK.get(m.get("severity", "info"), 9))

        injected = 0
        for msg in pending:
            skip_reason = _should_skip(msg, sess_state, now_ts)
            if not skip_reason and _body_is_empty(msg):
                skip_reason = "empty"
            if not skip_reason and injected >= BROADCAST_MAX_PER_PROMPT:
                skip_reason = "cap"

            span_attrs = {
                "session_id": session_id,
                "message_id": msg.get("id", ""),
                "channel": msg.get("channel") or "_global",
                "severity": msg.get("severity", "info"),
                "source": msg.get("source", ""),
                "bytes": len(msg.get("message", "")),
                "persistent": bool(msg.get("persistent")),
                "skipped": bool(skip_reason),
                "skip_reason": skip_reason or "",
            }

            if skip_reason:
                emit_span("brain.delivery", span_attrs)
                continue

            first_delivery = claim_delivery(session_id, msg["id"])
            if not msg.get("persistent") and not first_delivery:
                continue

            banner = format_broadcast_banner(msg)
            inject_context(banner, kind="alert" if msg.get("severity") in ("critical", "nuclear") else "brain")
            injection_trace.record_broadcast(session_id, msg)
            emit_span("brain.delivery", span_attrs)
            emitter.when_last_sent(partial(_record_delivery, session_id, msg, now_ts))
            injected += 1
    except Exception:
        pass


def context_kind(context: str) -> str:
    """Budget kind of a formatted broadcast block: an alert only when it carries a critical or nuclear message."""
    labels = "|".join(_SEVERITY_DISPLAY_LABEL[s] for s in ("nuclear", "critical"))
    return "alert" if re.search(rf"^  - \[(?:{labels})\] \(id:", context, re.MULTILINE) else "brain"


def get_pretool_context(session_id: str, *, claim_unseen: bool = True, agent_id: str = "") -> str | None:
    """Return PreToolUse broadcast context without what the session, or the sub agent that made the call, holds;
    get_pretool_broadcasts owns the BROADCAST_CRITICAL_ON_PRETOOL gate."""
    if not BROADCAST_ENABLED or worker_mode.active():
        return None

    try:
        if agent_id:
            _reopen_sub_agent(agent_id)
        unseen = get_unseen_broadcasts(session_id, claim=claim_unseen)
        msgs = {msg["id"]: msg for msg in unseen}
        for msg in get_pretool_broadcasts(session_id):
            if session_id in msg.get("delivered_to", []) or claim_unseen:
                msgs[msg["id"]] = msg
        msgs = _not_held(agent_id or session_id, list(msgs.values()))
        if not msgs:
            return None
        return format_critical_context(msgs, session_id if claim_unseen else "")
    except Exception:
        return None


def pretool_blocks(payload: dict[str, Any], session_id: str, can_inject: bool) -> list[tuple[str, str]]:
    context = get_pretool_context(session_id, claim_unseen=can_inject, agent_id=payload.get("agent_id", ""))
    return [(context_kind(context), context)] if context else []


def get_posttool_context(session_id: str) -> str | None:
    return get_pretool_context(session_id, claim_unseen=True)


def get_broadcast_context(session_id: str, message_ids: list[str]) -> str | None:
    wanted = set(message_ids)
    if not wanted or worker_mode.active():
        return None
    pending = [message for message in get_pending_broadcasts(session_id) if message.get("id") in wanted]
    pending.sort(key=lambda message: _SEVERITY_RANK.get(message.get("severity", "info"), 9))
    fresh = {message["id"] for message in _not_held(session_id, pending)}
    banners = []
    for message in pending:
        if _body_is_empty(message) or len(banners) >= BROADCAST_MAX_PER_PROMPT:
            continue
        if not claim_delivery(session_id, message["id"]) or message["id"] not in fresh:
            continue
        banners.append(format_broadcast_banner(message))
        injection_trace.record_broadcast(session_id, message)
    return "\n\n".join(banners) or None
