"""Rule refresh — one-shot re-injection of profile rules into running sessions.

When an operator runs `agentihooks refresh-rules`, a marker file is written
containing the current rule content and a snapshot of session IDs that were
alive at the time. On each session's next UserPromptSubmit, the hook checks
the marker; if that session is in the pending list and runs from the profile
home the marker was rendered from, it receives the rules collected from its
own config home as additionalContext, or a short reload notice when that home
keeps its doctrine on demand. Either way it is removed from the list.

Properties:
- Running sessions get the one-shot on their next prompt
- Sessions started AFTER the refresh never see the marker (they got fresh
  rules at SessionStart, so they don't need it)
- Each session consumes the marker at most once
- A session of a rendered home that keeps its doctrine on demand is told only of a text other than the one it started
  on or was last told of; a compaction takes it back to the text of its own home
- Markers auto-GC after MAX_AGE_SECONDS
"""

import hashlib
import json
import shlex
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hooks import state_file
from hooks.common import inject_context, log
from scripts.claude_config import claude_home

MAX_AGE_SECONDS = 24 * 3600
CANARY = "Profile binding canary:"
TOLD = "rules-told"
TOLD_SECONDS = 7 * 24 * 3600


def home_profile(home: Path) -> str | None:
    from scripts.profiles.homes import HOMES

    parts = home.resolve().parts
    if HOMES in parts[:-1]:
        return parts[parts.index(HOMES) + 1]
    return None


def profile_home(home: Path) -> str:
    return home_profile(home) or str(home.resolve())


def current_home(home: Path) -> Path:
    from scripts.profiles.homes import CURRENT

    resolved = home.resolve()
    if home_profile(resolved) is None:
        return home
    latest = resolved.parent.parent / CURRENT / resolved.name
    return latest if latest.is_dir() else home


def disclosed(home: Path) -> bool:
    """Whether the home keeps its doctrine on demand, so a session needs only to hear that it changed."""
    from hooks.context.doctrine_triggers import INDEX

    return (home / INDEX).is_file()


def reload_notice(home: Path) -> str:
    return "\n".join(
        [
            "=== PROFILE RELOADED ===",
            f"Refreshed at: {_iso_now()}",
            f"The rules and skills of this profile changed on disk. The newest are in this home: {shlex.quote(str(home))}",
            "Read CLAUDE.md of that home again before the next change: it supersedes the instructions loaded at the start.",
            "Read one document again when a step needs it: agentihooks doctrine read <id> --home <that home>",
            "List them: agentihooks doctrine index --home <that home>",
            "=== END PROFILE RELOADED ===",
        ]
    )


def home_rules(home: Path) -> str:
    if disclosed(home):
        return reload_notice(home)
    return collect_profile_rules(home / "rules", home / "CLAUDE.md", home / "CLAUDE.local.md")


def _content(home: Path) -> str:
    """The digest of what a session reads in a rendered home that keeps its doctrine on demand, "" for any other home.

    The name of the home and its canary are new with each render, so they are left out.
    """
    from hooks.context.doctrine_triggers import INDEX

    if home_profile(home) is None or not disclosed(home):
        return ""
    own = home.resolve()
    read = hashlib.sha256()
    documents = sorted((own / INDEX.parent / "docs").iterdir())
    for file in (own / "CLAUDE.md", *documents, *sorted(own.glob("skills/*/SKILL.md"))):
        lines = file.read_text(encoding="utf-8", errors="replace").replace(own.parent.name, "").splitlines()
        read.update("\n".join(line for line in lines if not line.startswith(CANARY)).encode())
    return read.hexdigest()


def _knows(session_id: str, content: str) -> bool:
    return bool(content) and content in state_file.read(TOLD, session_id, TOLD_SECONDS)


def _told(session_id: str, content: str) -> None:
    def only(kept: dict[str, Any]) -> None:
        kept.clear()
        kept[content] = True

    if content:
        state_file.update(TOLD, session_id, TOLD_SECONDS, only)


def started(payload: dict[str, Any]) -> None:
    """Note the text of the session's own home, which it has just read, so a refresh tells it only of another text.

    A session resumed on a home older than the newest keeps its note: it may know the newer text from a notice.
    """
    session_id, home = payload.get("session_id", ""), claude_home()
    behind = current_home(home).resolve() != home.resolve()
    if payload.get("source") == "resume" and behind and state_file.read(TOLD, session_id, TOLD_SECONDS):
        return
    state_file.drop(TOLD, session_id)
    try:
        _told(session_id, _content(home))
    except OSError as e:
        log("rules_refresh: start note failed", {"session_id": session_id, "error": str(e)})


def _refresh_dir() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "force_refresh"


def _marker_path(profile: str) -> Path:
    return _refresh_dir() / f"rules-{profile}.json"


def _iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_marker(profile: str) -> dict | None:
    path = _marker_path(profile)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        log("rules_refresh: marker read failed", {"profile": profile, "error": str(e)})
        return None


def _save_marker(profile: str, marker: dict) -> None:
    path = _marker_path(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marker, indent=2))


def _delete_marker(profile: str) -> None:
    try:
        _marker_path(profile).unlink(missing_ok=True)
    except OSError:
        pass


def _is_expired(marker: dict) -> bool:
    """Return True for a marker past MAX_AGE_SECONDS; a malformed marker counts as expired."""
    try:
        ts = datetime.strptime(marker["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        age = (datetime.now(UTC) - ts).total_seconds()
        return age > MAX_AGE_SECONDS
    except (KeyError, ValueError):
        return True


def _collect_pending_sessions() -> list[str]:
    """Snapshot of currently-alive session IDs from the broadcast registry.

    Only includes sessions marked 'alive' — dead or pruned sessions are skipped.
    """
    try:
        from hooks.context.broadcast import _load_sessions

        sessions = _load_sessions()
    except Exception as e:
        log("rules_refresh: session snapshot failed", {"error": str(e)})
        return []

    pending = []
    for sid, info in sessions.items():
        if info.get("status") == "alive":
            pending.append(sid)
    return pending


def write_refresh_marker(profile: str, payload: str, home: str | None = None) -> dict:
    """Write a one-shot refresh marker. Called by `agentihooks refresh-rules` CLI.

    Returns a summary dict with the written marker info.
    """
    pending = _collect_pending_sessions()
    content_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    marker = {
        "ts": _iso_now(),
        "profile": profile,
        "home": home or profile_home(claude_home()),
        "content_hash": content_hash,
        "payload": payload,
        "pending": pending,
    }
    _save_marker(profile, marker)
    log(
        "rules_refresh: marker written",
        {
            "profile": profile,
            "content_hash": content_hash,
            "pending_count": len(pending),
        },
    )
    return {
        "profile": profile,
        "content_hash": content_hash,
        "pending_count": len(pending),
        "pending": pending,
        "marker_path": str(_marker_path(profile)),
    }


def maybe_inject(session_id: str) -> None:
    """PromptSubmit handler: inject the rules on this session's own config home if it is pending.

    - If no marker exists → no-op
    - If marker is expired → delete it, no-op
    - If session_id not in pending → no-op
    - If the session's profile home differs from the marker's → consume without delivery
    - If the session started on this content of its home or was last told of it → consume without delivery
    - Otherwise: inject its own home's rules, remove session from pending, save (or delete if last one)
    """
    if not session_id:
        return
    refresh_dir = _refresh_dir()
    if not refresh_dir.exists():
        return

    for marker_file in refresh_dir.glob("rules-*.json"):
        profile = marker_file.stem.removeprefix("rules-")
        marker = _load_marker(profile)
        if not marker:
            continue

        if _is_expired(marker):
            log("rules_refresh: expired marker GCed", {"profile": profile})
            _delete_marker(profile)
            continue

        pending = marker.get("pending", [])
        if session_id not in pending:
            continue

        home = claude_home()
        latest = current_home(home)
        content = _content(latest)
        if marker.get("home") != profile_home(home):
            log("rules_refresh: other profile home skipped", {"profile": profile, "session_id": session_id})
        elif _knows(session_id, content):
            log("rules_refresh: known content skipped", {"profile": profile, "session_id": session_id})
        else:
            rules = home_rules(latest)
            inject_context(rules)
            _told(session_id, content)
            log(
                "rules_refresh: delivered",
                {
                    "profile": profile,
                    "session_id": session_id,
                    "content_hash": hashlib.sha256(rules.encode()).hexdigest()[:16],
                },
            )

        pending = [s for s in pending if s != session_id]
        if not pending:
            _delete_marker(profile)
            log("rules_refresh: marker drained", {"profile": profile})
        else:
            marker["pending"] = pending
            _save_marker(profile, marker)


def gc_all_expired() -> int:
    """Sweep and delete all expired markers. Returns count deleted."""
    refresh_dir = _refresh_dir()
    if not refresh_dir.exists():
        return 0
    deleted = 0
    for marker_file in refresh_dir.glob("rules-*.json"):
        profile = marker_file.stem.removeprefix("rules-")
        marker = _load_marker(profile)
        if not marker or _is_expired(marker):
            _delete_marker(profile)
            deleted += 1
    return deleted


def collect_profile_rules(
    profile_rules_dir: Path,
    claude_md_path: Path | None = None,
    claude_local_md_path: Path | None = None,
) -> str:
    """Read a profile's rules directory + CLAUDE.md + CLAUDE.local.md into a single injection payload.

    Order of inclusion (highest precedence last so it can override):
      1. CLAUDE.md (global profile)
      2. rules/*.md (profile rules, sorted)
      3. CLAUDE.local.md (user-level local override)

    Returns a formatted string suitable for inject_context.
    """
    parts: list[str] = []
    parts.append("=== PROFILE RULES REFRESH ===")
    parts.append(f"Refreshed at: {_iso_now()}")
    parts.append("Rule files on disk have changed. Below is the current state.")
    parts.append("These rules supersede the versions loaded at SessionStart.")
    parts.append("")

    if claude_md_path and claude_md_path.exists():
        parts.append(f"--- {claude_md_path.name} ---")
        parts.append(claude_md_path.read_text())
        parts.append("")

    if profile_rules_dir.exists():
        rule_files = sorted(profile_rules_dir.glob("*.md"))
        for rf in rule_files:
            parts.append(f"--- rules/{rf.name} ---")
            parts.append(rf.read_text())
            parts.append("")

    if claude_local_md_path and claude_local_md_path.exists():
        parts.append(f"--- {claude_local_md_path.name} (local override) ---")
        parts.append(claude_local_md_path.read_text())
        parts.append("")

    parts.append("=== END PROFILE RULES REFRESH ===")
    return "\n".join(parts)
