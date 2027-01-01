"""Brain writer hook — scans session transcript for brain markers, routes them.

Called at the stop of the brain connector (hooks.connectors.host). Reads appended transcript records,
extracts assistant response text, parses HTML comment markers, then POSTs
each marker to brain-api (``{BRAIN_URL}/marker``). Markers that cannot be
POSTed (brain-api down, BRAIN_URL unset) buffer in the local outbox and are
retried over HTTP on the next run, so the buffer self-empties once brain-api
is reachable again.

Outbox format: ~/.agentihooks/brain-outbox/<timestamp>-<type>-<uuid>.json
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hooks.common import log

_BLOCK_RE = re.compile(
    r"<!--\s*@(\w+)((?:\s+\w+=[^\s>]+|\s+\w+=\"[^\"]*\")*)\s*-->"
    r"(.*?)"
    r"<!--\s*@/\1\s*-->",
    re.DOTALL,
)
_ATTR_RE = re.compile(r'(\w+)=(?:"([^"]*)"|(\S+))')
_WRITER_TYPES = frozenset({"lesson", "milestone", "signal", "decision"})


_RESERVED_ATTRS = frozenset({"ts"})


def _parse_attrs(attr_str: str) -> dict[str, str]:
    """Parse marker attributes, dropping reserved names.

    `ts` is reserved: brain-api backdates a marker into its original dated
    vault files from attrs.ts, and that trust belongs only to the hook's own
    buffered-at timestamp — never to text the model emitted (which can echo
    injected content).
    """
    attrs = {m.group(1): m.group(2) or m.group(3) for m in _ATTR_RE.finditer(attr_str)}
    for k in _RESERVED_ATTRS:
        attrs.pop(k, None)
    return attrs


def _find_markers(text: str) -> list[dict[str, Any]]:
    """Extract brain markers from raw text. Returns list of marker dicts."""
    return [marker for marker, _ in _markers_at(text)]


def _markers_at(text: str) -> list[tuple[dict[str, Any], int]]:
    results = []
    for m in _BLOCK_RE.finditer(text):
        mtype = m.group(1).lower()
        if mtype not in _WRITER_TYPES:
            continue
        attrs = _parse_attrs(m.group(2))
        content = m.group(3).strip()
        if content:
            results.append(({"type": mtype, "attrs": attrs, "content": content}, m.start()))
    return results


def _stream_tag(handle: Any, pattern: re.Pattern[str], start: int) -> tuple[Any, int | None]:
    import codecs

    handle.seek(start)
    decoder = codecs.getincrementaldecoder("utf-8")("surrogateescape")
    buffer, base = "", start
    while True:
        chunk = handle.read(65536)
        buffer += decoder.decode(chunk, final=not chunk)
        match = pattern.search(buffer)
        if match:
            first = base + len(buffer[: match.start()].encode("utf-8", "surrogateescape"))
            last = base + len(buffer[: match.end()].encode("utf-8", "surrogateescape"))
            return (match.groups(), first, last), None
        keep = buffer.rfind("<!--")
        suffix = buffer[keep:] if keep >= 0 else ""
        if keep < 0 or "-->" in suffix or not re.match(r"<!--\s*(?:@|$)", suffix):
            keep = max(0, len(buffer) - 3)
        if not chunk:
            return None, base + keep if "<!--".startswith(buffer[keep:]) or buffer[keep:].startswith("<!--") else None
        base += len(buffer[:keep].encode("utf-8", "surrogateescape"))
        buffer = buffer[keep:]


def _scan_marker_stream(
    handle: Any, start: int, maximum: int, starts: list[int], stamps: list[Any]
) -> tuple[list[Any], int]:
    from bisect import bisect_right

    opening = re.compile(_BLOCK_RE.pattern.partition("(.*?)")[0], re.DOTALL)
    markers = []
    cursor, unresolved = start, None
    while len(markers) < maximum:
        found, partial = _stream_tag(handle, opening, cursor)
        if not found:
            if partial is not None:
                unresolved = partial if unresolved is None else min(unresolved, partial)
            break
        groups, first, body = found
        closing = re.compile(r"<!--\s*@/" + re.escape(groups[0]) + r"\s*-->", re.DOTALL)
        closed, _ = _stream_tag(handle, closing, body)
        if not closed:
            unresolved = first if unresolved is None else min(unresolved, first)
            cursor = first + 1
            continue
        _, end_body, cursor = closed
        if groups[0].lower() in _WRITER_TYPES:
            handle.seek(body)
            content = handle.read(end_body - body).decode("utf-8", "replace").strip()
            if content:
                marker = {"type": groups[0].lower(), "attrs": _parse_attrs(groups[1]), "content": content}
                stamp = stamps[bisect_right(starts, first) - 1]
                if stamp:
                    marker["at"] = stamp
                markers.append((marker, first))
    handle.seek(0, 2)
    stable = unresolved if unresolved is not None else (cursor if len(markers) >= maximum else handle.tell())
    return markers, stable


def _scan_marker_checkpoint(state: dict[str, Any], spool: Any, maximum: int) -> list[dict[str, Any]]:
    from bisect import bisect_right

    kept = state.setdefault("markers", [])
    starts, stamps = state.get("starts", []), state.get("stamps", [])
    scanned, stable = _scan_marker_stream(spool, state.get("start", 0), maximum - len(kept), starts, stamps)
    result = kept + [marker for marker, _ in scanned]
    state["markers"] = kept + [marker for marker, at in scanned if at < stable]
    state["start"] = stable
    index = max(0, bisect_right(starts, stable) - 1)
    state["starts"], state["stamps"] = starts[index:], stamps[index:]
    return result


def _parse_transcript_for_markers(transcript_path: str, max_markers: int) -> list[dict]:
    from hooks.memory.transcript_checkpoint import conversation_checkpoint

    if not transcript_path or not Path(transcript_path).exists():
        return []
    with conversation_checkpoint(transcript_path, f"brain-markers:{max_markers}") as checkpoint:
        state = checkpoint.state
        spool_path = checkpoint.storage.with_suffix(".text")
        with spool_path.open("r+b" if spool_path.exists() else "w+b") as spool:
            size = state.get("size", 0)
            spool.truncate(size)
            spool.seek(size)
            for rec in checkpoint.records():
                if (
                    len(state.get("markers", [])) >= max_markers
                    or rec.get("kind") not in ("assistant_text", "turn_complete")
                    or not rec.get("text")
                ):
                    continue
                pending = state.get("start", 0) < spool.tell()
                if not pending and "<!--" not in rec["text"]:
                    continue
                if spool.tell():
                    spool.write(b"\n")
                state.setdefault("starts", []).append(spool.tell())
                state.setdefault("stamps", []).append((rec.get("raw") or {}).get("timestamp"))
                spool.write(rec["text"].encode("utf-8"))
                if not pending:
                    _scan_marker_checkpoint(state, spool, max_markers)
            state["size"] = spool.tell()
            return _scan_marker_checkpoint(state, spool, max_markers)


def _destination() -> dict | None:
    from hooks._brain_http import brain_http_enabled
    from hooks.connectors.brain import brain_id
    from hooks.context import brain_routes
    from scripts.swarm import brain_binding
    from scripts.swarm_v2.keyspace import brain_identity

    binding = brain_binding.current(os.environ)
    if binding is not None:
        api = binding.get("api") if binding.get("status") == brain_binding.BOUND else ""
        try:
            brain = brain_identity(url=api)
        except ValueError:
            brain = "invalid"
        return {"brain": brain, "audience": "swarm", "reference": binding.get("api_env") or ""}
    if not brain_http_enabled():
        return None
    try:
        route = brain_routes.resolve(os.environ) or {}
    except brain_routes.Refused:
        route = {}
    return {"brain": brain_id(), "audience": "personal", "reference": route.get("token_env", "BRAIN_HTTP_TOKEN")}


def _scoped_outbox(outbox: Path, destination: dict | None) -> Path:
    return outbox if destination is None else outbox / f"{destination['audience']}-{destination['brain']}"


def _drain_folders(outbox: Path, destination: dict) -> list[Path]:
    """Return the outbox folders to drain, oldest first.

    Unbound legacy markers and the backlog belong to the personal path only; a swarm brain
    never adopts them. The backlog drains first so append-only vault targets stay chronological.
    """
    from hooks.connectors.brain import brain_id

    if destination["brain"] != brain_id():
        return []
    folders = [_scoped_outbox(outbox, destination)]
    if destination["audience"] == "personal":
        folders = [outbox.with_name(outbox.name + "-backlog"), outbox, *folders]
    return folders


def _write_to_outbox(markers: list[dict], session_id: str, outbox_dir: str) -> int:
    """Write markers as individual JSON files to the outbox directory.

    Each file is written to a temp name and renamed, so a killed hook never leaves a
    truncated JSON for the drain to quarantine.
    """
    destination = _destination()
    outbox = _scoped_outbox(Path(outbox_dir), destination)
    outbox.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    count = 0
    for marker in markers:
        ts = now.strftime("%Y%m%dT%H%M%S")
        uid = uuid.uuid4().hex[:8]
        filename = f"{ts}-{marker['type']}-{uid}.json"
        body, idem = _marker_request(marker, session_id)
        payload = {
            "type": marker["type"],
            "content": marker["content"],
            "attrs": body["attrs"],
            "idempotency_key": idem,
            "session_id": session_id,
            "agent_name": os.getenv("AGENTICORE_AGENT_NAME", os.getenv("USER", "unknown")),
            "project": os.getenv("CLAUDE_PROJECT_DIR", ""),
            "ts": now.isoformat(),
        }
        if destination is not None:
            payload["destination"] = destination
        tmp = outbox / f".{filename}.tmp"
        tmp.write_text(json.dumps(payload, indent=2))
        tmp.replace(outbox / filename)
        count += 1
    return count


def _marker_request(marker: dict, session_id: str, cwd: str | None = None) -> tuple[dict, str]:
    """Build the /marker POST body + idempotency key for one marker.

    The key depends only on the session, the event-time scope and the marker,
    never on the current folder, so every Stop and every outbox replay of one
    marker send the same key.
    """
    from hooks.context.project_identity import resolve_project
    from hooks.context.project_sessions import SCOPE_FIELDS, lookup, marker_scope

    attrs = dict(marker.get("attrs") or {})
    folder = os.getenv("CLAUDE_PROJECT_DIR", str(Path.cwd())) if cwd is None else cwd
    scope = marker["scope"] if "scope" in marker else marker_scope(session_id, marker, replay=cwd is not None)
    if scope is not None:
        for name in SCOPE_FIELDS:
            attrs.pop(name, None)
        for name, value in scope.items():
            attrs.setdefault(name, value)
    elif "attribution" not in attrs:
        identity = lookup(session_id) or resolve_project(attrs.get("cwd") or folder, {} if cwd is not None else None)
        if identity:
            for name, value in identity.attributes().items():
                attrs.setdefault(name, value)
    attrs.setdefault("session_id", session_id)
    attrs.setdefault("source", attrs.get("source") or os.getenv("AGENTICORE_AGENT_NAME", "agent"))

    content = marker["content"][:4096]
    body = {
        "type": marker["type"],
        "content": content,
        "attrs": attrs,
    }
    return body, _marker_key(marker, session_id, scope or {}, content)


def _marker_key(marker: dict, session_id: str, scope: dict, content: str) -> str:
    from hooks.config import AGENTIHOOKS_HOME
    from hooks.connectors.brain import brain_id
    from scripts.swarm_v2 import keyspace

    recorded = marker.get("idempotency_key")
    if isinstance(recorded, str) and keyspace.MARKER_KEY.fullmatch(recorded):
        return recorded
    record = keyspace.installation(Path(AGENTIHOOKS_HOME))
    if not keyspace.current(marker.get("at"), record):
        return keyspace.legacy_marker_key(session_id, marker["type"], content)
    namespace = keyspace.Namespace(record.installation_id, brain_id(), str(scope.get("project_id", "")))
    return keyspace.marker_key(namespace, session_id, marker["type"], str(scope.get("task", "")), content)


def _publish_to_http(markers: list[dict], session_id: str) -> tuple[int, list[dict]]:
    """POST each marker to brain-api /marker.

    Returns (success_count, failed_markers). Failed markers buffer in the
    outbox so nothing is lost on transient HTTP failure.
    """
    from hooks._brain_http import brain_http_enabled, post

    if not brain_http_enabled():
        return 0, markers

    success = 0
    failed: list[dict] = []
    for marker in markers:
        body, idem = _marker_request(marker, session_id)
        response = post("/marker", body=body, idempotency_key=idem)
        if response and response.get("ok"):
            success += 1
        else:
            failed.append(marker)
    return success, failed


def _drain_outbox(outbox_dir: str) -> int:
    """Re-POST buffered markers; delete each file once brain-api accepts it.

    Also sweeps the outbox's ``-backlog`` sibling — the dir where a stuck pile
    was parked in the SSH-sync era — so orphaned markers self-deliver once
    brain-api is reachable, with no cron and no manual replay.

    A payload the server rejects outright (400/404/422) quarantines with a
    .bad suffix exactly like an unparseable file — one poison marker must not
    wedge every file sorted after it, forever, on every session. Any other
    refusal (server down, 5xx, stale credentials) stops the loop; those are
    caller/server conditions where retrying the rest is futile and deleting
    anything would destroy good markers. Each file's original ``ts`` rides in
    attrs so brain-api backdates the marker instead of stamping replay time.

    401/403/429 never quarantine: those are credential or rate conditions, and
    quarantining on them would destroy the whole queue over a stale token. The outbox
    may be shared, so a file a concurrent drain already removed is skipped, never fatal.
    """
    from hooks._brain_http import brain_http_enabled, post

    if not brain_http_enabled():
        return 0
    outbox = Path(outbox_dir)
    destination = _destination()
    files = [f for d in _drain_folders(outbox, destination) if d.is_dir() for f in sorted(d.glob("*.json"))]

    drained = 0
    for f in files:
        try:
            payload = json.loads(f.read_text())
            attrs = dict(payload.get("attrs") or {})
            if payload.get("ts"):
                attrs.setdefault("ts", payload["ts"])
            marker = {
                "type": payload["type"],
                "content": payload["content"],
                "attrs": attrs,
                "idempotency_key": payload.get("idempotency_key"),
            }
            body, idem = _marker_request(
                marker,
                payload.get("session_id") or "",
                payload.get("cwd") or payload.get("project", ""),
            )
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            try:
                f.rename(f.with_name(f.name + ".bad"))
                log("brain_writer: quarantined unparseable outbox file", {"file": f.name})
            except OSError:
                pass
            continue
        if payload.get("destination", destination) != destination:
            continue

        response = post("/marker", body=body, idempotency_key=idem, surface_http_errors=True)
        status = (response or {}).get("__http_status__")
        if status in (400, 404, 422):
            try:
                f.rename(f.with_name(f.name + ".bad"))
                log(
                    "brain_writer: quarantined server-rejected outbox file",
                    {"file": f.name, "status": status},
                )
            except OSError:
                pass
            continue
        if not (response and response.get("ok")):
            break
        try:
            f.unlink()
        except FileNotFoundError:
            pass
        drained += 1
    return drained


def write_markers(session_id: str, transcript_path: str, last_message: str = "") -> dict:
    """Scan transcript for brain markers, POST to brain-api, buffer failures.

    Args:
        last_message: The last assistant message from the Stop payload.
            Used as fallback when the JSONL transcript hasn't been flushed yet
            (race condition in -p mode).

    Markers buffered by earlier runs are retried before new ones. HTTP is the only
    transport; any marker that fails to POST stays in the outbox for the next drain.
    """
    from hooks.connectors.host import connector_settings

    told = connector_settings()
    if not told["BRAIN_WRITER_ENABLED"]:
        return {"markers": 0, "reason": "disabled"}
    outbox, max_markers = told["BRAIN_WRITER_OUTBOX"], told["BRAIN_WRITER_MAX_MARKERS"]

    from hooks.telemetry import span_ctx

    with span_ctx(
        "brain.marker_write",
        {
            "session_id": session_id,
            "transcript_path": transcript_path or "<fallback>",
            "source": "transcript" if transcript_path else "last_message",
        },
    ) as span:
        drained = _drain_outbox(outbox)

        if transcript_path:
            from hooks.context.project_sessions import observe_transcript

            observe_transcript(session_id, transcript_path)
        markers = _parse_transcript_for_markers(transcript_path, max_markers)

        if not markers and last_message:
            now = datetime.now(timezone.utc).isoformat()
            markers = [{**m, "at": now} for m in _find_markers(last_message)[:max_markers]]
        if not markers:
            span.set_attrs({"markers_found": 0, "outbox_drained": drained})
            return {"markers": 0, "drained": drained}

        from hooks.context.project_sessions import marker_scope, unattributed_session_events_total

        markers = [{**m, "scope": marker_scope(session_id, m)} for m in markers]
        scopes = [m["scope"] for m in markers if m["scope"] is not None]
        span.set_attrs({"unattributed_session_events_total": unattributed_session_events_total(scopes)})

        http_count, pending = _publish_to_http(markers, session_id)
        outbox_count = _write_to_outbox(pending, session_id, outbox) if pending else 0

        span.set_attrs(
            {
                "markers_found": len(markers),
                "http_count": http_count,
                "outbox_count": outbox_count,
                "outbox_drained": drained,
                "marker_types": ",".join(m["type"] for m in markers),
            }
        )
        return {
            "markers": len(markers),
            "http": http_count,
            "outbox": outbox_count,
            "drained": drained,
            "types": [m["type"] for m in markers],
        }
