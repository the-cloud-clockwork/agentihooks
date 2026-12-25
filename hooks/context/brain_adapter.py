"""Brain adapter — pluggable source-to-channel bridge for brain content injection.

Reads brain content from a configurable source and publishes it to a broadcast channel,
which handles per-turn delivery to subscribed sessions.

Source types:
    file — reads markdown files from a directory (NFS mount, vault path, etc.)
    http — reads the kernel brain-api feed

Brain files carry YAML frontmatter with id, title, priority, ttl and severity.

Config (env vars via hooks.config): BRAIN_ENABLED, BRAIN_SOURCE_TYPE, BRAIN_SOURCE_PATH,
BRAIN_CHANNEL, BRAIN_REFRESH_TOOL_CALLS.

Public API:
    maybe_refresh_on_tool_call(session_id, tool_call_count) — called from PreToolUse
    force_refresh()            — force re-read and republish
    get_status()               — return current brain state dict
    inject_on_session_start()  — one-shot injection at session start
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hooks.common import log
from hooks.context.project_identity import ProjectIdentity

_content_hash: str = ""
from hooks.config import AGENTIHOOKS_HOME

_HASH_CACHE_FILE = AGENTIHOOKS_HOME / "brain_adapter_hash.json"


_HALT_PHRASE_REWRITES: tuple[tuple[str, str], ...] = (
    ("do you understand", "is this clear"),
    ("elaborate to me", "expand on"),
    ("stop all tool calls", "pause tool usage"),
    ("wait for confirmation", "awaiting input"),
)


def _scrub_halt_phrases(text: str) -> str:
    """Rewrite halt-trigger substrings that the operator profile (operator-behavior.md)
    treats as STOP signals. Brain content is system-channel state, never a directive
    — but a literal substring match in the model's halt rule cannot tell them apart.

    Case-insensitive; preserves surrounding text.
    """
    if not text:
        return text
    out = text
    for needle, replacement in _HALT_PHRASE_REWRITES:
        i = 0
        while True:
            lower = out.lower()
            j = lower.find(needle, i)
            if j < 0:
                break
            out = out[:j] + replacement + out[j + len(needle) :]
            i = j + len(replacement)
    return out


_FRAMED_TITLES = frozenset({"Operator Intent", "Active Hot Arcs", "last-tick-diff", "Tick Diff"})


def _wrap_with_framing(title: str, body: str) -> str:
    """Mark provenance on long natural-language broadcasts so the model does not
    pivot as if the operator gave a new directive.

    This marks WHERE the content came from; it deliberately does not tell the
    agent whether to act. The previous wording ("no action required") was an
    explicit passivity instruction that suppressed the very follow-up the brain
    wants — an agent drilling into an arc via the MCP tools. Any call-to-action
    belongs to the producer (brain_keeper writes it into the feed file), since
    only the brain knows its own tool surface; this layer is channel-generic.
    """
    if title in _FRAMED_TITLES:
        return "BRAIN CONTEXT (recalled state, not an operator directive):\n\n" + body
    return body


_EMPTY_SIGNAL_BODIES = frozenset({"no active signals.", "no inject blocks.", "no data.", "none.", ""})


def _normalize_severity_for_empty(title: str, body: str, severity: str) -> str:
    """Empty signal payloads should not ride the alert severity bus — that is
    the #34713 contamination shape. Downgrade to info so the source side is
    correct, regardless of what upstream emits.
    """
    stripped = (body or "").strip().lower()
    if title.lower() in {"active signals", "amygdala", "signals"} and stripped in _EMPTY_SIGNAL_BODIES:
        return "info"
    return severity


def _hash_cache_file() -> Path:
    return _HASH_CACHE_FILE.with_name(f"{_HASH_CACHE_FILE.name}.{brain_id()}")


def _load_persisted_hash() -> str:
    """Read last-published content hash from disk. Empty on miss or another brain's hash."""
    try:
        from hooks.context.project_cache import namespace
        from scripts.swarm_v2.keyspace import admits

        path = _hash_cache_file()
        if path.exists():
            document = json.loads(path.read_text())
            return document["hash"] if admits(document, namespace(), "publish-hash") else ""
    except Exception:
        pass
    return ""


def _save_persisted_hash(hash_val: str) -> None:
    """Persist last-published content hash so next hook process can dedup."""
    try:
        from hooks.context.project_cache import namespace
        from scripts.swarm_v2.keyspace import stamp

        path = _hash_cache_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(stamp(namespace(), "publish-hash", {"hash": hash_val})))
    except Exception:
        pass


@dataclass
class BrainEntry:
    id: str
    title: str
    content: str
    priority: int = 5
    ttl: int = 3600
    severity: str = "info"
    metadata: dict = field(default_factory=dict)
    file: str = ""


class BrainSource:
    """Abstract interface for brain content sources."""

    def fetch(self) -> list[BrainEntry]:
        raise NotImplementedError


class BrainSourceUnavailable(RuntimeError):
    pass


class FileBrainSource(BrainSource):
    """Reads brain content from a directory of markdown files with YAML frontmatter."""

    def __init__(self, brain_dir: str | Path):
        self.brain_dir = Path(brain_dir).expanduser()

    def fetch(self) -> list[BrainEntry]:
        if not self.brain_dir.is_dir():
            raise BrainSourceUnavailable(f"brain source directory unavailable: {self.brain_dir}")

        entries = []
        for md_file in sorted(self.brain_dir.glob("*.md")):
            try:
                text = md_file.read_text()
                fm, body = _parse_frontmatter(text)
                if not body.strip():
                    continue
                entries.append(
                    BrainEntry(
                        id=fm.get("id", md_file.stem),
                        title=fm.get("title", md_file.stem),
                        content=body.strip(),
                        priority=int(fm.get("priority", 5)),
                        ttl=int(fm.get("ttl", 3600)),
                        severity=fm.get("severity", "info"),
                        metadata=fm,
                        file=str(md_file),
                    )
                )
            except Exception as e:
                log("brain_adapter: failed to read file", {"file": str(md_file), "error": str(e)})

        entries.sort(key=lambda e: e.priority, reverse=True)
        return entries


class HttpBrainSource(BrainSource):
    """Reads brain content from kernel kb-router /feed over HTTP.

    When BRAIN_URL is set, agentihooks resolves feed entries against the
    kernel instead of a filesystem mount. Response shape mirrors
    `feed_payload()` in kb-router: hot_arcs + inject_blocks + entries, each
    carrying the same frontmatter fields that FileBrainSource produces.

    HTTP failures raise so the adapter can preserve last-known-good context.
    """

    def fetch(self) -> list[BrainEntry]:
        from hooks._brain_http import get
        from hooks.config import BRAIN_URL

        payload = get("/feed")
        if not isinstance(payload, dict) or not any(key in payload for key in ("hot_arcs", "inject_blocks", "entries")):
            raise BrainSourceUnavailable("brain-api /feed unavailable or invalid")

        entries: list[BrainEntry] = []
        buckets = [
            payload.get("hot_arcs") or [],
            payload.get("inject_blocks") or [],
            payload.get("entries") or [],
        ]
        seen: set[str] = set()
        for bucket in buckets:
            for item in bucket:
                if not isinstance(item, dict):
                    continue
                entry_id = str(item.get("id") or item.get("title") or "")
                if not entry_id or entry_id in seen:
                    continue
                seen.add(entry_id)
                content = (item.get("content") or "").strip()
                if not content:
                    continue
                try:
                    priority = int(item.get("priority", 5))
                except (TypeError, ValueError):
                    priority = 5
                try:
                    ttl = int(item.get("ttl", 3600))
                except (TypeError, ValueError):
                    ttl = 3600
                entries.append(
                    BrainEntry(
                        id=entry_id,
                        title=str(item.get("title") or entry_id),
                        content=content,
                        priority=priority,
                        ttl=ttl,
                        severity=str(item.get("severity") or "info"),
                        metadata=item.get("metadata") or {},
                        file=f"{BRAIN_URL}/feed",
                    )
                )
        entries.sort(key=lambda e: e.priority, reverse=True)
        return entries


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """Parse YAML frontmatter from markdown text. Returns (frontmatter_dict, body)."""
    if not text.startswith("---"):
        return {}, text

    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text

    fm_text = parts[1].strip()
    body = parts[2]

    fm = {}
    for line in fm_text.splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            fm[key.strip()] = value.strip().strip('"').strip("'")

    return fm, body


def _get_source() -> BrainSource | None:
    """Create the configured brain source.

    Precedence:
      1. BRAIN_URL set → HttpBrainSource (kernel kb-router /feed)
      2. BRAIN_SOURCE_TYPE == "file" → FileBrainSource (legacy filesystem)
    """
    try:
        from hooks._brain_http import brain_http_enabled
        from hooks.config import BRAIN_SOURCE_PATH, BRAIN_SOURCE_TYPE
    except ImportError:
        return None

    if brain_http_enabled():
        return HttpBrainSource()
    if BRAIN_SOURCE_TYPE == "file":
        return FileBrainSource(BRAIN_SOURCE_PATH)
    return None


def brain_id() -> str:
    from hooks._brain_http import brain_http_enabled
    from hooks.config import BRAIN_SOURCE_PATH, BRAIN_SOURCE_TYPE, BRAIN_URL
    from scripts.swarm_v2.keyspace import brain_identity

    try:
        if brain_http_enabled():
            return brain_identity(url=BRAIN_URL)
    except ValueError:
        return "invalid"
    return brain_identity(path=BRAIN_SOURCE_PATH) if BRAIN_SOURCE_TYPE == "file" else "none"


def feed_channel() -> str:
    from hooks.config import BRAIN_CHANNEL

    return f"{BRAIN_CHANNEL}@{brain_id()}"


def _trim_hot_arcs_table(content: str, top_n: int) -> str:
    """If content contains a markdown table with header 'Arc | Heat | ...', keep top_n rows."""
    lines = content.splitlines()
    header_idx = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("| Arc") and "Heat" in stripped:
            header_idx = i
            break
    if header_idx is None or header_idx + 2 >= len(lines):
        return content
    sep_idx = header_idx + 1
    data_start = header_idx + 2
    data_end = data_start
    while data_end < len(lines) and lines[data_end].strip().startswith("|"):
        data_end += 1
    kept = lines[data_start : data_start + top_n]
    dropped = (data_end - data_start) - len(kept)
    tail = lines[data_end:]
    result = lines[: sep_idx + 1] + kept
    if dropped > 0:
        result.append(f"| ... | ... | ... | ... | *({dropped} more arcs trimmed)* |")
    result.extend(tail)
    return "\n".join(result)


def _shrink_entry(entry: BrainEntry, top_n: int, max_bytes: int) -> BrainEntry:
    content = entry.content
    if top_n > 0:
        content = _trim_hot_arcs_table(content, top_n)
    if max_bytes > 0 and len(content) > max_bytes:
        content = content[:max_bytes] + f"\n…[+{len(entry.content) - max_bytes} bytes trimmed]"
    if content == entry.content:
        return entry
    return BrainEntry(
        id=entry.id,
        title=entry.title,
        content=content,
        priority=entry.priority,
        ttl=entry.ttl,
        severity=entry.severity,
        metadata=entry.metadata,
    )


def _publish_entries(entries: list[BrainEntry]) -> dict:
    """Publish brain entries to the broadcast channel.

    Entries whose content hash survives into the new batch are kept rather than cleared,
    so their ids and delivery state stay stable across ticks and dedup still applies.
    """
    try:
        from hooks.config import (
            BRAIN_CHANNEL,
            BRAIN_HOT_ARCS_TOP_N,
            BRAIN_PAYLOAD_MAX_BYTES,
        )
    except ImportError:
        return {"changed": False, "created": 0, "created_ids": [], "removed": 0, "active": 0}
    channel = feed_channel()

    from hooks.context.broadcast import _msg_hash, reconcile_channel_broadcasts, retire_channel_source
    from hooks.telemetry import span_ctx

    entries = [_shrink_entry(e, BRAIN_HOT_ARCS_TOP_N, BRAIN_PAYLOAD_MAX_BYTES) for e in entries]
    total_bytes = sum(len(e.content) for e in entries)
    with span_ctx(
        "brain.inject",
        {
            "channel": channel,
            "entry_count": len(entries),
            "total_bytes": total_bytes,
        },
    ) as span:
        new_hashes: dict[str, BrainEntry] = {}
        for entry in entries:
            entry.content = _scrub_halt_phrases(entry.content)
            entry.content = _wrap_with_framing(entry.title, entry.content)
            entry.severity = _normalize_severity_for_empty(entry.title, entry.content, entry.severity)
            probe = {
                "channel": channel,
                "severity": entry.severity,
                "message": f"[{entry.title}]\n{entry.content}".strip(),
            }
            new_hashes[_msg_hash(probe)] = entry

        result = reconcile_channel_broadcasts(
            channel,
            [
                {
                    "message": f"[{entry.title}]\n{entry.content}",
                    "severity": entry.severity,
                    "ttl_seconds": entry.ttl,
                    "source": "brain-adapter",
                    "persistent": True,
                    "origin": {"id": entry.id, "file": entry.file},
                }
                for entry in new_hashes.values()
            ],
        )
        retire_channel_source(BRAIN_CHANNEL, "brain-adapter")
        span.set_attrs(
            {
                "published_count": result["created"],
                "removed_count": result["removed"],
                "active_count": result["active"],
            }
        )
        return result


def _compute_hash(entries: list[BrainEntry]) -> str:
    """Compute a hash of entries to detect changes."""
    from hooks.config import BRAIN_HOT_ARCS_TOP_N, BRAIN_PAYLOAD_MAX_BYTES

    raw = json.dumps(
        {
            "channel": feed_channel(),
            "hot_arcs_top_n": BRAIN_HOT_ARCS_TOP_N,
            "payload_max_bytes": BRAIN_PAYLOAD_MAX_BYTES,
            "entries": [
                {
                    "id": e.id,
                    "title": e.title,
                    "content": e.content,
                    "priority": e.priority,
                    "ttl": e.ttl,
                    "severity": e.severity,
                    "metadata": e.metadata,
                    "file": e.file,
                }
                for e in entries
            ],
        },
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def clear_session_state(session_id: str) -> None:
    return None


def maybe_refresh_on_tool_call(
    session_id: str,
    tool_call_count: int,
    *,
    claim_delivery: bool = True,
) -> str | None:
    try:
        from hooks.config import BRAIN_ENABLED, BRAIN_REFRESH_TOOL_CALLS
    except ImportError:
        return None
    if not BRAIN_ENABLED or tool_call_count <= 0:
        return None
    if tool_call_count % max(1, BRAIN_REFRESH_TOOL_CALLS) != 0:
        return None
    from hooks.connectors import brain

    if brain.served():
        return None
    result = _refresh()
    from hooks.context.broadcast import get_broadcast_context
    from hooks.context.project_cache import project_context
    from hooks.context.task_context import offer

    project = offer(session_id, "PreToolUse", project_context(session_id), claim_delivery, "refresh")
    if not claim_delivery:
        return None
    fleet = get_broadcast_context(session_id, result["created_ids"]) if result else None
    return "\n\n".join(part for part in (project, fleet) if part) or None


def _refresh() -> dict | None:
    """Re-read the brain env and source, then publish; a long-lived caller must not republish from a repointed source."""
    global _content_hash

    try:
        from hooks.config import reload_brain_env

        reload_brain_env()
    except Exception:  # noqa: BLE001
        pass

    source = _get_source()
    if source is None:
        return None

    try:
        entries = source.fetch()
    except Exception as e:
        log("brain_adapter: source fetch failed", {"error": str(e)})
        return None

    from hooks.context.project_cache import store_feed

    store_feed(entries)
    new_hash = _compute_hash(entries)
    result = _publish_entries(entries)
    _content_hash = new_hash
    _save_persisted_hash(new_hash)
    log(
        "brain_adapter: published",
        {
            "created": result["created"],
            "removed": result["removed"],
            "active": result["active"],
            "hash": new_hash,
        },
    )
    return result


def force_refresh() -> bool:
    """Force re-read and atomically reconcile the source."""
    result = _refresh()
    return bool(result and result["changed"])


RECALL_HITS = 5
RECALL_MIN_WORD = 4


def _bound_task(env: Mapping[str, str]) -> dict[str, Any]:
    """Return the bound swarm task's row, or an empty one when unbound or unreadable."""
    from scripts.swarm_ledger.storage import read_ledger  # pyright: ignore[reportUnknownVariableType]

    slug, task_id = env.get("AGENTIHOOKS_SWARM"), env.get("AGENTIHOOKS_SWARM_TASK")
    if not (slug and task_id):
        return {}
    folder = Path(env.get("LEDGER_DIR") or Path.home() / "development-ledger").expanduser()
    ledger: dict[str, Any] | None = read_ledger(folder, slug, f"tasks/{task_id}")  # pyright: ignore[reportUnknownVariableType]
    tasks: list[dict[str, Any]] = (ledger or {}).get("tasks", [])
    bound = [t for t in tasks if t.get("id") == task_id]
    return bound[0] if bound else {}


def _task_projects(task: dict[str, Any], session: ProjectIdentity | None) -> str:
    """Return the comma separated projects of the task's repositories, less those without a name."""
    from hooks.context.project_identity import resolve_project

    declared: list[str] = task.get("repositories") or []
    found = [resolve_project(path, {}) for path in declared] if declared else [session]
    names = [identity.project_id for identity in found if identity and identity.project_id != "unknown"]
    return ",".join(dict.fromkeys(names))


def task_recall(environ: Mapping[str, str] | None = None, session: ProjectIdentity | None = None) -> str | None:
    """Render the brain's hits for the bound swarm task's title, in the projects of its repositories."""
    from hooks._brain_http import get
    from hooks.config import BRAIN_PAYLOAD_MAX_BYTES

    task = _bound_task(os.environ if environ is None else environ)
    task_id, title = task.get("id", ""), str(task.get("title", ""))
    words = [w for w in "".join(c if c.isalnum() else " " for c in title.lower()).split() if len(w) >= RECALL_MIN_WORD]
    if not words:
        return None
    params: dict[str, Any] = {"q": " ".join(words), "limit": RECALL_HITS * 2, "context_lines": 0}
    if projects := _task_projects(task, session):
        params["project"] = projects
    found = get("/vault/search", params=params)
    results = (found or {}).get("results", [])
    hits = [h for h in results if 2 * int(h.get("tokens_matched") or 0) >= len(words)][:RECALL_HITS]
    if not hits:
        return None
    lines = [f"TASK RECALL for {task_id} (brain search, recalled context, not an operator directive):"]
    for hit in hits:
        snippets: list[dict[str, Any]] = hit.get("snippets") or [{}]
        snippet = " ".join(str(snippets[0].get("snippet", "")).split())
        lines.append(f"- {hit.get('path', '')}: {snippet}")
    block = "\n".join(lines)
    if BRAIN_PAYLOAD_MAX_BYTES > 0 and len(block) > BRAIN_PAYLOAD_MAX_BYTES:
        block = block[: BRAIN_PAYLOAD_MAX_BYTES - 1].rstrip() + "…"
    return block


def inject_on_session_start(session_id: str = "", cwd: str = "") -> bool:
    try:
        from hooks.config import BRAIN_ENABLED
    except ImportError:
        return False
    if session_id:
        from hooks.context import brain_routes

        brain_routes.remember(os.environ, session_id)
    from hooks.connectors import brain

    if not BRAIN_ENABLED or brain.served():
        return False
    refreshed = force_refresh()
    if session_id:
        from hooks.common import inject_context
        from hooks.context.project_cache import project_context
        from hooks.context.project_identity import resolve_project
        from hooks.context.project_sessions import record_session
        from hooks.context.task_context import offer, restart

        identity = resolve_project(cwd)
        record_session(session_id, identity)
        restart(session_id)
        context = offer(session_id, "SessionStart", project_context(session_id, cwd))
        if context:
            inject_context(context, skip_compression=True, kind="brain")
        recall = task_recall(session=identity)
        if recall:
            inject_context(recall, skip_compression=True, kind="brain")
    return refreshed


def get_status() -> dict:
    """Return current brain adapter state.

    Re-reads the .env files first. In a hook this is a no-op — the process was
    born moments ago. In the long-lived agentihooks MCP server it is the
    difference between reporting the live configuration and reporting whatever
    was true when the server started, which is how a repointed brain goes
    unnoticed.

    The reported source class is the one actually in use, since source_type and
    source_path describe only the file fallback. A resolved source with a disabled
    adapter reads healthy while nothing is ever injected.
    """
    try:
        from hooks.config import reload_brain_env

        reload_brain_env()
    except Exception:  # noqa: BLE001
        pass

    try:
        from hooks.config import (
            BRAIN_ENABLED,
            BRAIN_HTTP_TOKEN,
            BRAIN_REFRESH_TOOL_CALLS,
            BRAIN_SOURCE_PATH,
            BRAIN_SOURCE_TYPE,
            BRAIN_URL,
        )
    except ImportError:
        return {"enabled": False, "error": "config not loaded"}
    from hooks.context import brain_routes, task_context
    from hooks.context.project_cache import FALLBACK, cache_scope_mismatch_total, scoped_feed_fallback_total

    source = _get_source()
    entry_count = 0
    source_error = ""
    if source:
        try:
            entry_count = len(source.fetch())
        except Exception as exc:
            source_error = str(exc)

    warnings: list[str] = []
    if source and not BRAIN_ENABLED:
        warnings.append(
            f"{type(source).__name__} resolved and readable, but BRAIN_ENABLED is false — "
            "no brain content reaches any session"
        )
    if BRAIN_URL and not BRAIN_HTTP_TOKEN:
        warnings.append(
            "BRAIN_URL is set with no BRAIN_HTTP_TOKEN or KB_ROUTER_TOKEN — "
            "every read and every marker POST answers 401"
        )
    if source_error:
        warnings.append(f"brain source unavailable — {source_error}")

    channel = feed_channel()
    active_broadcasts = 0
    try:
        from hooks.context.broadcast import _load_broadcasts

        active_broadcasts = sum(
            1
            for message in _load_broadcasts(cleanup=True)
            if message.get("channel") == channel and message.get("source") == "brain-adapter"
        )
    except Exception:
        pass
    if not source_error and entry_count != active_broadcasts:
        warnings.append(f"brain feed has {entry_count} entries but channel has {active_broadcasts} active broadcasts")

    return {
        "enabled": BRAIN_ENABLED,
        "active_source": type(source).__name__ if source else None,
        "brain_url": BRAIN_URL,
        "source_type": BRAIN_SOURCE_TYPE,
        "source_path": str(BRAIN_SOURCE_PATH),
        "channel": channel,
        "refresh_tool_calls": BRAIN_REFRESH_TOOL_CALLS,
        "entry_count": entry_count,
        "active_broadcasts": active_broadcasts,
        "content_hash": _content_hash or _load_persisted_hash(),
        "cache_scope_mismatch_total": cache_scope_mismatch_total(),
        FALLBACK: scoped_feed_fallback_total(),
        task_context.OUTCOMES: task_context.outcomes(),
        brain_routes.FAILURES: brain_routes.failures(os.environ),
        "warnings": warnings,
    }
