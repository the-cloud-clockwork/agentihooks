"""Rule refresh — one-shot re-injection of profile rules into running sessions.

When an operator runs `agentihooks doctrine reload`, a marker file is written
containing a snapshot of the session IDs alive at the time and, for a home
that keeps its doctrine on demand, a notice with the ids of the documents
changed, added and removed and their addresses. On each session's next
UserPromptSubmit, the hook checks the marker; if that session is in the
pending list and runs from the profile home the marker was rendered from, it
receives that notice, or the rules collected from its own config home when
that home keeps no doctrine on demand. Either way it is removed from the list.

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
from collections.abc import Sequence
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path
from typing import Any, TypedDict

from hooks import state_file
from hooks.common import inject_context, log
from hooks.context.injection_budget import units
from scripts.claude_config import claude_home

MAX_AGE_SECONDS = 24 * 3600
NOTICE_LIMIT = 2_000
CANARY = "Profile binding canary:"
TOLD = "rules-told"
TOLD_SECONDS = 7 * 24 * 3600


class DoctrineIndex(TypedDict):
    home: str
    docs: dict[str, tuple[str, str]]


def home_profile(home: Path) -> str | None:
    """The seat a rendered home serves: its profile, or for the home of a swarm launch the swarm seat of it."""
    from scripts.profiles.homes import HOMES, MANAGED, bound

    resolved = home.resolve()
    parts = resolved.parts
    if HOMES in parts[:-1]:
        return parts[parts.index(HOMES) + 1] + (MANAGED if bound(resolved.parent) else "")
    return None


def profile_home(home: Path) -> str:
    return home_profile(home) or str(home.resolve())


def current_home(home: Path) -> Path:
    from scripts.profiles.homes import newest

    resolved = home.resolve()
    seat = home_profile(resolved)
    if seat is None:
        return home
    latest = newest(resolved.parents[3], seat) / resolved.name
    return latest if latest.is_dir() else home


def disclosed(home: Path) -> bool:
    """Whether the home keeps its doctrine on demand, so a session needs only to hear that it changed."""
    from hooks.context.doctrine_triggers import INDEX

    return (home / INDEX).is_file()


def reload_notice(home: Path, changes: Sequence[str] = ()) -> str:
    address = shlex.quote(str(home))
    if units(address) > NOTICE_LIMIT // 2:
        address = "the current profile home shown by agentihooks doctrine index"
    return "\n".join(
        [
            "=== PROFILE RELOADED ===",
            f"Refreshed at: {_iso_now()}",
            f"The rules and skills of this profile changed on disk. The newest are in this home: {address}",
            *changes,
            "Read CLAUDE.md of that home again before the next change: it supersedes the instructions loaded at the start.",
            "Read one document again when a step needs it: agentihooks doctrine read <id> --home <that home>",
            "List them: agentihooks doctrine index --home <that home>",
            "=== END PROFILE RELOADED ===",
        ]
    )


def doctrine_index(home: Path) -> DoctrineIndex | None:
    """The served id of each document a home keeps, with its address and the digest of its text; None for a home that
    keeps none or cannot be read."""
    if not disclosed(home):
        return None
    from hooks.doctrine.index import served
    from scripts.profiles import doctrine

    docs: dict[str, tuple[str, str]] = {}
    try:
        texts = doctrine.texts(home)
        for row in doctrine.record(home)["docs"]:
            name, address = served(row["group"], row["id"])
            docs[name] = (address, hashlib.sha256(texts[row["id"]].encode()).hexdigest())
    except (OSError, ValueError, KeyError) as e:
        log("rules_refresh: index read failed", {"home": str(home), "error": str(e)})
        return None
    return {"home": str(home), "docs": docs}


def kept_indexes(home: Path) -> list[DoctrineIndex]:
    """The index of the newest home of this home's profile and of each older one still kept for its sessions."""
    latest = current_home(home)
    seat = home_profile(latest)
    kept = sorted(latest.resolve().parent.parent.glob("*/claude")) if seat else []
    older = [path for path in kept if home_profile(path) == seat]
    homes = dict.fromkeys(path.resolve() for path in (latest, *older))
    return [index for path in homes if (index := doctrine_index(path)) is not None]


def _heard(known: Sequence[DoctrineIndex], after: DoctrineIndex) -> DoctrineIndex:
    """One index to compare *after* with: of each document the version some session may know that differs from it."""
    docs: dict[str, tuple[str, str]] = {}
    for name in dict.fromkeys(name for index in (after, *known) for name in index["docs"]):
        now = after["docs"].get(name)
        version = next((old for index in known if (old := index["docs"].get(name)) != now), now)
        if version is not None:
            docs[name] = version
    return {"home": known[0]["home"], "docs": docs}


def doctrine_change_notice(before_index: DoctrineIndex, after_index: DoctrineIndex) -> str:
    """The reload notice with the ids changed, added and removed and their addresses, within NOTICE_LIMIT."""
    old, new = before_index["docs"], after_index["docs"]
    kinds = {
        "Changed": [name for name in new if name in old and old[name] != new[name]],
        "Added": [name for name in new if name not in old],
        "Removed": [name for name in old if name not in new],
    }
    told: dict[str, list[str]] = {kind: [] for kind in kinds}

    def notice() -> str:
        lines: list[str] = []
        for kind, names in kinds.items():
            if names:
                left = len(names) - len(told[kind])
                lines += [f"{kind}: {len(names)}", *told[kind], *([f"  and {left} more"] if left else [])]
        return reload_notice(Path(after_index["home"]), lines)

    text = notice()
    for row in zip_longest(*([(kind, name) for name in names] for kind, names in kinds.items())):
        for kind, name in filter(None, row):
            told[kind].append(f"  {name} → {(new.get(name) or old[name])[0]}")
            longer = notice()
            if units(longer) > NOTICE_LIMIT:
                return text
            text = longer
    return text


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


def preview(payload: str) -> tuple[str, list[str]]:
    """The digest of a payload and the live sessions a marker written now would wait for."""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16], _collect_pending_sessions()


def clear_marker(profile: str) -> int | None:
    """Take a pending marker back: how many sessions it waited for, None when there was none."""
    marker = _load_marker(profile)
    if marker is None:
        return None
    _delete_marker(profile)
    return len(marker.get("pending", []))


def write_change_marker(
    profile: str, known: Sequence[DoctrineIndex], latest: Path, home: str | None = None
) -> dict[str, Any] | None:
    """A marker whose payload names what changed from the known indexes to the newest home; None, with nothing written,
    when either side keeps no index to compare."""
    after = doctrine_index(latest)
    if after is None or not known:
        return None
    return write_refresh_marker(
        profile, doctrine_change_notice(_heard(known, after), after), home, content=_content(latest)
    )


def write_refresh_marker(
    profile: str, payload: str, home: str | None = None, content: str | None = None
) -> dict[str, Any]:
    """Write a one-shot refresh marker. Called by `agentihooks doctrine reload`.

    A marker with a content digest, the one of the text its payload is about, has its payload delivered as it is.
    Returns a summary dict with the written marker info.
    """
    content_hash, pending = preview(payload)
    marker = {
        "ts": _iso_now(),
        "profile": profile,
        "home": home or profile_home(claude_home()),
        "content_hash": content_hash,
        "payload": payload,
        "pending": pending,
    }
    if content is not None:
        marker["content"] = content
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
    - Otherwise: inject the marker's notice or its own home's rules, remove session from pending, save (or delete if
      last one)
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
            named = "content" in marker and disclosed(latest)
            rules = marker["payload"] if named else home_rules(latest)
            inject_context(rules)
            _told(session_id, marker["content"] if named else content)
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
