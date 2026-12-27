"""Enforcement system — operator-curated rules told once at session start and once after each compaction.

No severity or per-session targeting; global entries reach every session, local entries only their
project. Every entry ends at its ends_at: seven days after it is set unless the operator sets a longer
time (scripts.ttl); git entries without ends_at end seven days after scripts.ttl.SHIPPED_AT_MS. The
loader drops ended entries from every layer and the tick deletes them from the runtime store. The
cadence field is kept for compatibility and ignored; nothing repeats on a tool call count.

Resolution (priority: local > runtime > profile chain > user bundle > shared bundle > bundle):
  1. <bundle_path>/enforcements.json                          → source: "bundle"
     <shared_bundle_path>/enforcements.json                   → source: "shared_bundle"
     <user_bundle_path>/enforcements.json                     → source: "user_bundle"
  2. each active built-in, bundle, or linked profile            → source: "profile"
  3. ~/.agentihooks/enforcements.json                          → source: "runtime"
  4. <project>/.agentihooks/enforcements.json                  → source: "local"

A hive never loads the runtime store, so with a hive configured a global set writes the root bundle's
enforcements.json and is refused without one. Counters are per session in
~/.agentihooks/enforcement_counters.json; session-keyed files drop their oldest sessions past a cap.
"""

import functools
import hashlib
import json
import os
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hooks import state_file
from hooks.compat import fcntl
from hooks.config import (
    ENFORCEMENT_COUNTER_FILE,
    ENFORCEMENT_DELIVERY_STATE_FILE,
    ENFORCEMENT_FILE,
    ENFORCEMENT_INJECTION_ENABLED,
)
from hooks.context import doctrine_triggers, injection_trace, quarantine, tool_matcher
from hooks.targets import codex_home, copilot_home, current_target
from scripts import ttl
from scripts.claude_config import claude_home


def _store_path() -> Path:
    return Path(ENFORCEMENT_FILE).expanduser()


TYPES = {"message": "message", "rule": "path", doctrine_triggers.SECTION: "section"}
HIVE_REFUSAL = (
    "a hive is configured and hives load enforcements only from the bundle and profiles in git, never from the "
    "runtime store: link the root bundle with 'agentihooks init --bundle <bundle path>', set the enforcement "
    "again, then commit and push the bundle's enforcements.json"
)


class EnforcementError(ValueError):
    """An enforcement write the store refuses."""


def _global_store() -> Path:
    """The store a global set writes: the root bundle's enforcements.json when a hive is configured, else runtime."""
    from hooks.context.conditions import hive_configured

    if not hive_configured():
        return _store_path()
    bundle = _get_bundle_path()
    if bundle is None:
        raise EnforcementError(HIVE_REFUSAL)
    return profile_chain.layer_root(bundle) / "enforcements.json"


def _live(entries: list[dict[str, Any]], now_ms: int) -> list[dict[str, Any]]:
    return [entry for entry in entries if not ttl.expired(entry, now_ms)]


def _now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _counter_path() -> Path:
    return Path(ENFORCEMENT_COUNTER_FILE).expanduser()


def _delivery_path() -> Path:
    return Path(ENFORCEMENT_DELIVERY_STATE_FILE).expanduser()


def _load_store(path: Path | None = None) -> list[dict[str, Any]]:
    p = path or _store_path()
    if not p.exists() or p.stat().st_size == 0:
        return []
    try:
        data = json.loads(p.read_text())
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            entries = data.get("enforcements", [])
            return entries if isinstance(entries, list) else []
        return []
    except (json.JSONDecodeError, OSError):
        return []


def _save_store(entries: list[dict[str, Any]], path: Path | None = None) -> None:
    p = path or _store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps({"enforcements": entries}, indent=2))
    os.replace(str(tmp), str(p))


def _load_counters() -> dict:
    p = _counter_path()
    if not p.exists() or p.stat().st_size == 0:
        return {}
    try:
        data = json.loads(p.read_text())
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_counters(state: dict) -> None:
    p = _counter_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(_recent(state)))
    os.replace(str(tmp), str(p))


def _load_delivery_state() -> dict[str, list[str]]:
    path = _delivery_path()
    if not path.exists() or path.stat().st_size == 0:
        return {}
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_delivery_state(state: dict[str, list[str]]) -> None:
    path = _delivery_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(_recent(state)))
    os.replace(str(tmp), str(path))


_SESSION_KEEP = 500
DIGESTS = "enforcement-digests"
DIGESTS_KEPT_S = 7 * 86_400.0


def _recent(state: dict) -> dict:
    if len(state) <= _SESSION_KEEP:
        return state
    return dict(list(state.items())[-_SESSION_KEEP:])


@contextmanager
def _file_lock(path: Path):
    lock = path.with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _delivery_lock():
    return _file_lock(_delivery_path())


from hooks.context import profile_chain


def _get_bundle_path() -> Path | None:
    return profile_chain.bundle_path(profile_chain.read_state())


def _get_user_bundle_path() -> Path | None:
    return profile_chain.user_bundle_path(profile_chain.read_state())


def _get_shared_bundle_path() -> Path | None:
    return profile_chain.shared_bundle_path(profile_chain.read_state())


def _get_active_profile() -> str | None:
    return profile_chain.active_profile(profile_chain.read_state())


def _get_linked_profiles() -> dict[str, Path]:
    return profile_chain.linked_profiles(profile_chain.read_state())


def _load_json_enforcements(path: Path, source: str) -> list[dict[str, Any]]:
    if not path.exists() or path.stat().st_size == 0:
        return []
    try:
        data = json.loads(path.read_text())
        if isinstance(data, list):
            entries = data
        elif isinstance(data, dict):
            entries = data.get("enforcements", [])
            if not isinstance(entries, list):
                return []
        else:
            return []
        for e in entries:
            e["source"] = source
            e["store"] = str(path)
        return entries
    except (json.JSONDecodeError, OSError):
        return []


def _load_bundle_enforcements() -> list[dict[str, Any]]:
    bp = _get_bundle_path()
    if not bp:
        return []
    return _load_json_enforcements(profile_chain.layer_root(bp) / "enforcements.json", "bundle")


def _load_shared_bundle_enforcements() -> list[dict[str, Any]]:
    sp = _get_shared_bundle_path()
    if not sp:
        return []
    return _load_json_enforcements(profile_chain.layer_root(sp) / "enforcements.json", "shared_bundle")


def _load_user_bundle_enforcements() -> list[dict[str, Any]]:
    up = _get_user_bundle_path()
    if not up:
        return []
    return _load_json_enforcements(profile_chain.layer_root(up) / "enforcements.json", "user_bundle")


def _load_profile_enforcements() -> list[dict[str, Any]]:
    from scripts.master_claude_login import rendered_overlays

    profile = _get_active_profile()
    if not profile:
        return []
    home = {"claude": claude_home, "codex": codex_home, "copilot": copilot_home}[current_target()]()
    profile = ",".join([profile, *rendered_overlays(home, os.environ.get("AGENTIHOOKS_AGENT_NAME"))])
    entries = []
    bundle, user, shared = _get_bundle_path(), _get_user_bundle_path(), _get_shared_bundle_path()
    chain = profile_chain.rendered_dirs(bundle, profile, _get_linked_profiles(), user, shared)
    for _name, profile_dir in profile_chain.unlayered(chain, (bundle, shared, user)):
        entries.extend(_load_json_enforcements(profile_dir / "enforcements.json", "profile"))
    return entries


def _local_store_path(cwd: str | Path | None, *, create_parent: bool = False) -> Path:
    from hooks.context.project_resources import project_resource_path

    return project_resource_path("enforcements.json", cwd, create_parent=create_parent)


def _load_local_enforcements(cwd: str | Path | None) -> list[dict[str, Any]]:
    if cwd is None:
        return []
    try:
        return _load_json_enforcements(_local_store_path(cwd), "local")
    except ValueError:
        return []


def load_all_enforcements(cwd: str | Path | None = None) -> list[dict[str, Any]]:
    """Merge bundle → shared bundle → user bundle → profile → runtime → local, without the entries that ended."""
    now = _now_ms()
    by_id: dict[str, dict] = {}
    bundles = [*_load_bundle_enforcements(), *_load_shared_bundle_enforcements(), *_load_user_bundle_enforcements()]
    for e in _live(bundles, now):
        eid = e.get("id")
        if eid:
            by_id[eid] = e
    for e in _live(_load_profile_enforcements(), now):
        eid = e.get("id")
        if eid:
            by_id[eid] = e
    for e in runtime_enforcements(now):
        eid = e.get("id")
        if eid:
            by_id[eid] = e
    for e in _live(_load_local_enforcements(cwd), now):
        eid = e.get("id")
        if eid:
            by_id[eid] = e
    return list(by_id.values())


def runtime_enforcements(now_ms: int | None = None) -> list[dict[str, Any]]:
    """The runtime store's entries that have not ended, each marked with its source and store; a hive never loads them."""
    entries = _live(_load_store(), _now_ms() if now_ms is None else now_ms)
    for e in entries:
        e["source"] = "runtime"
        e["store"] = str(_store_path())
    return entries


def expire_runtime(now_ms: int) -> list[str]:
    """Delete the runtime store's ended entries and return their ids."""
    with _file_lock(_store_path()):
        entries = _load_store()
        ended = [e for e in entries if ttl.expired(e, now_ms)]
        if ended:
            _save_store([e for e in entries if not ttl.expired(e, now_ms)])
    return [str(e.get("id", "?")) for e in ended]


def add_enforcement(
    message: str,
    cadence: int,
    tag: str | None = None,
    *,
    local: bool = False,
    cwd: str | Path | None = None,
    matcher: str | None = None,
    enforcement_type: str = "message",
    path: str | Path | None = None,
) -> str | None:
    if enforcement_type not in TYPES:
        return None
    if enforcement_type == "message" and (not message or not message.strip()):
        return None
    if enforcement_type == doctrine_triggers.SECTION and not path:
        return None
    if enforcement_type == "rule":
        path = resolve_rule_path(path)
    if not isinstance(cadence, int) or cadence < 1:
        return None
    if matcher:
        try:
            matcher = tool_matcher.parse(matcher).token
        except ValueError:
            return None
    enforcement_id = uuid.uuid4().hex[:8]
    now = _now_ms()
    entry = {
        "id": enforcement_id,
        "type": enforcement_type,
        "cadence": cadence,
        "tag": tag or "",
        "created_at": ttl.iso(now),
        "ends_at": ttl.iso(ttl.ends_at(now)),
    }
    if enforcement_type != "message":
        entry[TYPES[enforcement_type]] = str(path)
    else:
        entry["message"] = message.strip()
    if matcher:
        entry["matcher"] = matcher
    store = _local_store_path(cwd, create_parent=True) if local else _global_store()
    entries = _load_store(store)
    entries.append(entry)
    _save_store(entries, store)
    return enforcement_id


def set_ttl(
    enforcement_id: str, ttl_ms: int, *, operator: bool, local: bool = False, cwd: str | Path | None = None
) -> bool:
    """Set the entry's ends_at to `ttl_ms` after its creation; above seven days only when `operator` holds."""
    store = _local_store_path(cwd) if local else _global_store()
    entries = _load_store(store)
    entry = next((e for e in entries if e.get("id") == enforcement_id), None)
    if entry is None:
        return False
    created = ttl.to_ms(entry.get("created_at"))
    try:
        entry["ends_at"] = ttl.iso(ttl.ends_at(_now_ms() if created is None else created, ttl_ms, operator=operator))
    except ttl.TtlError as e:
        raise EnforcementError(str(e)) from e
    _save_store(entries, store)
    return True


def resolve_rule_path(path: str | Path | None, cwd: str | Path | None = None) -> Path:
    if path is None or not str(path).strip():
        raise ValueError("rule path is required")
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = Path(cwd or Path.cwd()) / candidate
    try:
        candidate = candidate.resolve(strict=True)
    except OSError as e:
        raise ValueError(f"rule file does not exist: {candidate}") from e
    if not candidate.is_file():
        raise ValueError(f"rule path is not a file: {candidate}")
    from hooks.context.credential_guard import sensitive_kind

    if sensitive_kind(str(candidate)):
        raise ValueError(f"credential files cannot be enforcement rules: {candidate}")
    try:
        candidate.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"rule file is not UTF-8 text: {candidate}") from e
    except OSError as e:
        raise ValueError(f"rule file cannot be read: {candidate}") from e
    return candidate


def list_enforcements(*, local: bool = False, cwd: str | Path | None = None) -> list[dict[str, Any]]:
    if local:
        return _live(_load_json_enforcements(_local_store_path(cwd), "local"), _now_ms())
    return load_all_enforcements()


def clear_enforcement(
    enforcement_id: str | None = None,
    tag: str | None = None,
    *,
    local: bool = False,
    cwd: str | Path | None = None,
) -> int:
    store = _local_store_path(cwd) if local else _store_path()
    if local and not store.exists():
        return 0
    entries = _load_store(store)
    if enforcement_id is None and not tag:
        count = len(entries)
        _save_store([], store)
        return count
    if enforcement_id:
        remaining = [e for e in entries if e.get("id") != enforcement_id]
    else:
        remaining = [e for e in entries if e.get("tag") != tag]
    count = len(entries) - len(remaining)
    _save_store(remaining, store)
    return count


def increment_and_get_count(session_id: str) -> int:
    """Increment the per-session tool-call counter and return the new value."""
    with _file_lock(_counter_path()):
        state = _load_counters()
        cur = int(state.pop(session_id, 0)) + 1
        state[session_id] = cur
        _save_counters(state)
        return cur


def _state_key(session_id: str, agent_id: str = "") -> str:
    return f"{session_id}/{agent_id}" if session_id and agent_id else session_id


def _claim_unseen_enforcements(
    session_id: str, entries: list[dict[str, Any]], *, claim: bool = True
) -> list[dict[str, Any]]:
    if not session_id:
        return entries
    with _delivery_lock():
        state = _load_delivery_state()
        seen = set(state.get(session_id, []))
        unseen = [entry for entry in entries if entry.get("id") and entry["id"] not in seen]
        if claim and unseen:
            state[session_id] = sorted(seen | {entry["id"] for entry in unseen})
            _save_delivery_state(state)
            _keep_digests(session_id, unseen)
        return unseen


def _digest(entry: dict[str, Any]) -> str:
    return hashlib.sha256(format_enforcement_banner(entry).encode()).hexdigest()


def _keep_digests(key: str, told: list[dict[str, Any]]) -> None:
    """Keep past the end of a session which text of each enforcement it was told; a sub agent is never resumed."""
    if "/" not in key:
        digests = {entry["id"]: _digest(entry) for entry in told}
        state_file.update(DIGESTS, key, DIGESTS_KEPT_S, lambda state: state.update(digests))


def _bring_back(session_id: str, cwd: str) -> None:
    """Count as told what a resumed conversation still holds: every enforcement whose text is the one it was told.

    When that cannot be read nothing counts as told, and the start tells every enforcement again.
    """
    from hooks.common import log

    try:
        kept = state_file.read(DIGESTS, session_id, DIGESTS_KEPT_S) if session_id else {}
        held = [entry for entry in _tool_entries(cwd) if entry.get("id") in kept] if kept else []
        _claim_unseen_enforcements(session_id, [entry for entry in held if kept[entry["id"]] == _digest(entry)])
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RuntimeError, ImportError) as e:
        log("enforcement resume failed", {"error": str(e)})


@functools.lru_cache(maxsize=256)
def _parse_matcher(token: str) -> tool_matcher.Matcher:
    return tool_matcher.parse(token)


def _split_by_matcher(
    entries: list[dict[str, Any]], tool_name: str | None = None, tool_input: dict | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split into (global entries, matched entries that match this tool call)."""
    plain, matched = [], []
    for entry in entries:
        token = entry.get("matcher")
        if not token:
            plain.append(entry)
            continue
        try:
            matcher = _parse_matcher(str(token))
        except ValueError as e:
            from hooks.common import log

            log("enforcement skipped — invalid matcher", {"id": entry.get("id"), "error": str(e)})
            continue
        if tool_name is not None and matcher.matches(tool_name, tool_input):
            matched.append(entry)
    return plain, matched


def _enforcement_message(msg: dict) -> str:
    message = msg.get("message", "")
    if msg.get("type") == "rule":
        try:
            path = resolve_rule_path(msg.get("path"))
            message = path.read_text(encoding="utf-8")
        except (ValueError, OSError, UnicodeDecodeError) as e:
            from hooks.common import log

            log("rule enforcement file unavailable", {"id": msg.get("id"), "error": str(e)})
            message = f"RULE FILE UNAVAILABLE: {e}"
    if msg.get("type") == doctrine_triggers.SECTION:
        _, message = doctrine_triggers.section_told(msg)
    return message


def format_enforcement_banner(msg: dict) -> str:
    message = _enforcement_message(msg)
    if msg.get("type") == doctrine_triggers.TYPE:
        return message
    tag = msg.get("tag") or ""
    enforcement_id = msg.get("id", "")

    lines = [
        "=== ENFORCEMENT [IMPORTANT] ===",
        f"ID: {enforcement_id}",
    ]
    if msg.get("matcher"):
        lines.append(f"Matcher: {msg['matcher']}")
    if msg.get("type") == "rule":
        lines.extend(["Type: rule", f"Path: {msg.get('path', '')}"])
    if msg.get("type") == doctrine_triggers.SECTION:
        lines.append("Type: section")
    if tag:
        lines.append(f"Tag: {tag}")
    lines.extend([message, "=" * 30])
    return "\n".join(lines)


def format_enforcement_context(msgs: list[dict[str, Any]]) -> str:
    if not msgs:
        return ""
    return "\n\n".join(format_enforcement_banner(m) for m in msgs)


def format_enforcement_digest(msgs: list[dict[str, Any]]) -> str:
    lines = ["=== ENFORCEMENTS [IMPORTANT] ==="]
    for m in msgs:
        if m.get("type") == "rule":
            lines.append(f"{m.get('id')} (rule {m.get('path')}):\n{_enforcement_message(m)}")
        elif m.get("type") == doctrine_triggers.SECTION:
            lines.append(f"{m.get('id')} (section):\n{_enforcement_message(m)}")
        else:
            lines.append(f"{m.get('id')}: {_enforcement_message(m)}")
    return "\n".join(lines)


def _deliver(
    session_id: str,
    entries: list[dict[str, Any]],
    *,
    record: bool = True,
    render: Callable[[list[dict[str, Any]]], str] = format_enforcement_context,
) -> str | None:
    entries = quarantine.keep(
        session_id, "enforcement", entries, lambda e: [e.get("id")], injection_trace.enforcement_text
    )
    if not entries:
        return None
    if record:
        injection_trace.record_enforcements(session_id, entries)
    return render(entries)


def get_session_start_enforcements(session_id: str, cwd: str | Path | None = None, *, agent_id: str = "") -> str | None:
    if not ENFORCEMENT_INJECTION_ENABLED:
        return None
    try:
        plain, _ = _split_by_matcher(load_all_enforcements(cwd))
        unseen = _claim_unseen_enforcements(_state_key(session_id, agent_id), plain)
        return _deliver(session_id, unseen, render=format_enforcement_digest)
    except Exception:
        return None


def inject_at_start(payload: dict[str, Any]) -> None:
    """Tell a starting session or sub agent every enforcement it has not been told; a compact start tells them all again.

    A resumed Claude Code session still holds what it was told, so it gets only the new and the changed ones.
    """
    from hooks.common import inject_context, log

    try:
        session_id = payload.get("session_id", "")
        if payload.get("source") == "compact":
            reset_session_delivery(session_id)
        elif payload.get("source") == "resume" and current_target() == "claude":
            _bring_back(session_id, payload.get("cwd", ""))
        elif not payload.get("agent_id"):
            state_file.drop(DIGESTS, session_id)
        context = get_session_start_enforcements(
            session_id, payload.get("cwd", ""), agent_id=payload.get("agent_id", "")
        )
        if context:
            inject_context(context, also_log=False, skip_compression=True, kind="enforcement")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        log("enforcement start failed", {"error": str(e)})


def get_user_prompt_enforcements(session_id: str, cwd: str | Path | None = None) -> str | None:
    if not ENFORCEMENT_INJECTION_ENABLED:
        return None
    try:
        plain, _ = _split_by_matcher(load_all_enforcements(cwd))
        return _deliver(session_id, _claim_unseen_enforcements(session_id, plain))
    except Exception:
        return None


def _tool_entries(cwd: str | Path | None) -> list[dict[str, Any]]:
    """What a tool call can be told: the enforcements, and the digests of the home's doctrine."""
    return [*load_all_enforcements(cwd), *doctrine_triggers.entries()]


def get_pretool_enforcements(
    session_id: str,
    cwd: str | Path | None = None,
    *,
    claim_unseen: bool = True,
    agent_id: str = "",
    tool_name: str | None = None,
    tool_input: dict | None = None,
) -> str | None:
    """Return the banners for enforcements this session or sub agent has not been told since its start or last compaction."""
    if not ENFORCEMENT_INJECTION_ENABLED:
        return None
    try:
        plain, matched = _split_by_matcher(_tool_entries(cwd), tool_name, tool_input)
        unseen = _claim_unseen_enforcements(_state_key(session_id, agent_id), plain + matched, claim=claim_unseen)
        return _deliver(session_id, unseen, record=claim_unseen)
    except Exception:
        return None


def get_posttool_enforcements(
    session_id: str,
    cwd: str | Path | None = None,
    *,
    agent_id: str = "",
    tool_name: str | None = None,
    tool_input: dict | None = None,
) -> str | None:
    if not ENFORCEMENT_INJECTION_ENABLED:
        return None
    try:
        plain, matched = _split_by_matcher(_tool_entries(cwd), tool_name, tool_input)
        return _deliver(session_id, _claim_unseen_enforcements(_state_key(session_id, agent_id), plain + matched))
    except Exception:
        return None


def claim_told(payload: dict[str, Any], session_id: str, tool_name: str, context: str) -> None:
    """Mark told only the unseen enforcements whose whole banner is in the context that went out."""
    if not (ENFORCEMENT_INJECTION_ENABLED and context):
        return
    try:
        plain, matched = _split_by_matcher(
            _tool_entries(payload.get("cwd", "")), tool_name, payload.get("tool_input") or {}
        )
        key = _state_key(session_id, payload.get("agent_id", ""))
        unseen = _claim_unseen_enforcements(key, plain + matched, claim=False)
        told = [entry for entry in unseen if format_enforcement_banner(entry) in context]
        if told:
            _claim_unseen_enforcements(key, told)
            injection_trace.record_enforcements(session_id, told)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return


def pretool_blocks(payload: dict[str, Any], session_id: str, tool_name: str) -> list[tuple[str, str]]:
    """The unclaimed enforcement banners for this tool call, claimed only by claim_told once they went out."""
    context = get_pretool_enforcements(
        session_id,
        payload.get("cwd", ""),
        claim_unseen=False,
        agent_id=payload.get("agent_id", ""),
        tool_name=tool_name,
        tool_input=payload.get("tool_input") or {},
    )
    return [("enforcement", context)] if context else []


def reset_session_counter(session_id: str) -> None:
    with _file_lock(_counter_path()):
        state = _load_counters()
        if session_id in state:
            del state[session_id]
            _save_counters(state)


def reset_session_delivery(session_id: str, *, with_agents: bool = False) -> None:
    """Forget what the session was told; with_agents, at its end, also forgets every one of its sub agents.

    The digests a resume reads outlive the end of a session and leave with a compaction.
    """
    if not session_id:
        return
    if not with_agents:
        state_file.drop(DIGESTS, session_id)
    with _delivery_lock():
        state = _load_delivery_state()
        drop = [key for key in state if key == session_id or (with_agents and key.startswith(f"{session_id}/"))]
        for key in drop:
            del state[key]
        if drop:
            _save_delivery_state(state)


def forget_sub_agent(payload: dict[str, Any]) -> None:
    """Forget what a stopping sub agent was told; a payload without an agent id forgets nothing."""
    session_id, agent_id = payload.get("session_id", ""), payload.get("agent_id", "")
    if not (session_id and agent_id):
        return
    try:
        with _delivery_lock():
            state = _load_delivery_state()
            if state.pop(_state_key(session_id, agent_id), None) is not None:
                _save_delivery_state(state)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        from hooks.common import log

        log("enforcement sub agent forget failed", {"error": str(e)})
