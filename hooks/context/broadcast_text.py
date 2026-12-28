import logging
import re
import time
from functools import partial
from typing import Any

from hooks.context import injection_trace, worker_mode


def format_broadcast_banner(msg: dict[str, Any]) -> str:
    from hooks.context import broadcast

    severity_raw = msg.get("severity", "alert")
    severity = broadcast._display_label(severity_raw)
    source = msg.get("source", "unknown")
    message = broadcast._truncate_body(msg.get("message", ""), broadcast.BROADCAST_MAX_BYTES_PROMPT)
    msg_id = msg.get("id", "")

    lines = [
        f"=== BROADCAST [{severity}] ===",
        f"From: {source}",
    ]
    if msg_id:
        lines.append(f"ID: {msg_id}")
    lines.extend([message, "=" * 30])
    return "\n".join(lines)


def format_critical_context(msgs: list[dict[str, Any]], session_id: str = "") -> str:
    from hooks.context import broadcast

    if not msgs:
        return ""
    msgs = [m for m in msgs if not broadcast._body_is_empty(m)]
    if not msgs:
        return ""
    seen: dict[str, dict[str, Any]] = {}
    for m in msgs:
        h = m.get("content_hash") or broadcast._msg_hash(m)
        prev = seen.get(h)
        if prev is None or (m.get("created_at", "") > prev.get("created_at", "")):
            seen[h] = m
    deduped = list(seen.values())
    deduped.sort(key=lambda m: broadcast._SEVERITY_RANK.get(m.get("severity", "info"), 9))

    header = "BROADCAST ALERTS (PreToolUse):"
    lines = [header]
    if broadcast.BROADCAST_MAX_BYTES_PRETOOL <= 0:
        for m in deduped:
            msg_id = m.get("id", "")
            sev = broadcast._display_label(m.get("severity", "alert"))
            lines.append(f"  - [{sev}] (id:{msg_id}) {m.get('message', '')}")
            injection_trace.record_broadcast(session_id, m)
    else:
        budget = max(0, broadcast.BROADCAST_MAX_BYTES_PRETOOL - len(header.encode("utf-8")) - 1)
        for m in deduped:
            msg_id = m.get("id", "")
            sev = broadcast._display_label(m.get("severity", "alert"))
            body = broadcast._truncate_body(m.get("message", ""), max(0, budget // max(1, len(deduped))))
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
    from hooks.context import broadcast

    if not broadcast.BROADCAST_ENABLED or worker_mode.active():
        return

    try:
        from hooks.common import inject_context
        from hooks.targets import emitter
        from hooks.telemetry import emit_span

        pending = broadcast.get_pending_broadcasts(session_id)
        now_ts = time.time()
        state = broadcast._load_delivery_state()
        sess_state = state.get(session_id, {})

        pending.sort(key=lambda m: broadcast._SEVERITY_RANK.get(m.get("severity", "info"), 9))

        injected = 0
        for msg in pending:
            skip_reason = broadcast._should_skip(msg, sess_state, now_ts)
            if not skip_reason and broadcast._body_is_empty(msg):
                skip_reason = "empty"
            if not skip_reason and injected >= broadcast.BROADCAST_MAX_PER_PROMPT:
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

            first_delivery = broadcast.claim_delivery(session_id, msg["id"])
            if not msg.get("persistent") and not first_delivery:
                continue

            banner = broadcast.format_broadcast_banner(msg)
            inject_context(banner, kind="alert" if msg.get("severity") in ("critical", "nuclear") else "brain")
            injection_trace.record_broadcast(session_id, msg)
            emit_span("brain.delivery", span_attrs)
            emitter.when_last_sent(partial(broadcast._record_delivery, session_id, msg, now_ts))
            injected += 1
    except Exception:
        logging.exception("broadcast delivery failed")


def context_kind(context: str) -> str:
    from hooks.context import broadcast

    labels = "|".join(broadcast._SEVERITY_DISPLAY_LABEL[s] for s in ("nuclear", "critical"))
    return "alert" if re.search(rf"^  - \[(?:{labels})\] \(id:", context, re.MULTILINE) else "brain"


def get_pretool_context(session_id: str, *, claim_unseen: bool = True, agent_id: str = "") -> str | None:
    from hooks.context import broadcast

    if not broadcast.BROADCAST_ENABLED or worker_mode.active():
        return None

    try:
        if agent_id:
            broadcast._reopen_sub_agent(agent_id)
        unseen = broadcast.get_unseen_broadcasts(session_id, claim=claim_unseen)
        msgs = {msg["id"]: msg for msg in unseen}
        for msg in broadcast.get_pretool_broadcasts(session_id):
            if session_id in msg.get("delivered_to", []) or claim_unseen:
                msgs[msg["id"]] = msg
        msgs = broadcast._not_held(agent_id or session_id, list(msgs.values()))
        if not msgs:
            return None
        return broadcast.format_critical_context(msgs, session_id if claim_unseen else "")
    except Exception:
        logging.exception("broadcast tool context failed")
        return None


def pretool_blocks(payload: dict[str, Any], session_id: str, can_inject: bool) -> list[tuple[str, str]]:
    from hooks.context import broadcast

    context = broadcast.get_pretool_context(session_id, claim_unseen=can_inject, agent_id=payload.get("agent_id", ""))
    return [(broadcast.context_kind(context), context)] if context else []


def get_posttool_context(session_id: str) -> str | None:
    from hooks.context import broadcast

    return broadcast.get_pretool_context(session_id, claim_unseen=True)


def get_broadcast_context(session_id: str, message_ids: list[str]) -> str | None:
    from hooks.context import broadcast

    wanted = set(message_ids)
    if not wanted or worker_mode.active():
        return None
    pending = [message for message in broadcast.get_pending_broadcasts(session_id) if message.get("id") in wanted]
    pending.sort(key=lambda message: broadcast._SEVERITY_RANK.get(message.get("severity", "info"), 9))
    fresh = {message["id"] for message in broadcast._not_held(session_id, pending)}
    banners = []
    for message in pending:
        if broadcast._body_is_empty(message) or len(banners) >= broadcast.BROADCAST_MAX_PER_PROMPT:
            continue
        if not broadcast.claim_delivery(session_id, message["id"]) or message["id"] not in fresh:
            continue
        banners.append(broadcast.format_broadcast_banner(message))
        injection_trace.record_broadcast(session_id, message)
    return "\n\n".join(banners) or None
