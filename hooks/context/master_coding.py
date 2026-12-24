"""The master hotfix window: the operator's typed allow-master-coding, anywhere in his prompt and in any case, lets the master seat
code until he types deny-master-coding or disallow-master-coding, or the session restarts.

Only a prompt the operator typed in the master pane opens or closes it; agent text, tool output and relays never do.
"""

import json
import os
import re
import time
from collections.abc import Mapping
from glob import glob
from pathlib import Path
from typing import Any

from hooks.context.shell_commands import located

OPEN = re.compile(r"(?<![\w-])allow-master-coding(?![\w-])", re.IGNORECASE)
CLOSE = re.compile(r"(?<![\w-])(?:deny|disallow)-master-coding(?![\w-])", re.IGNORECASE)
PERMISSION_TOOLS = ("AskUserQuestion", "ExitPlanMode")
MASTER_TASK = re.compile(r"master(?:-\d+)?")
PROTECTION = re.compile(r"\bgh\s+(?:ruleset\b|api\b[^\n;&|]*(?:/rulesets\b|/branches/[^\s/]+/protection\b))")
PROTECTION_MUTATION = re.compile(r"(?:create|update|delete)(?:RepositoryRuleset|BranchProtectionRule)\b")
GRAPHQL = re.compile(r"(?:^|/)graphql(?:[?#]|$)")
FILE_MARKS = re.compile(r"[=@<]")
SHELL_BREAKS = re.compile(r"[\s'\"`();|&]+")
NOTICES = {
    "open": "Master hotfix window open until deny-master-coding or a session restart: the master may create a worktree with wt.sh new, edit "
    "inside it, commit, push its branch and, in agentihooks and agentihooks-bundle, push it straight to dev on green, "
    "no pull request. Main, rulesets, branch protection, credential files and secrets stay closed. deny-master-coding ends it.",
    "closed": "Master hotfix window closed: the master no longer edits code.",
}
CREDENTIALS = re.compile(
    r"(?:^|/)(?:\.env(?:\.[\w.-]+)?|[\w.-]+\.env|\.netrc|\.npmrc|\.pypirc|\.git-credentials|\.pgpass)$"
)
TEMPLATES = (".example", ".sample", ".template", ".dist")
PROTECTION_REFUSAL = (
    "BLOCKED: the master never changes rulesets or branch protection, inside the hotfix window or out of it."
)


def seat_path(session_id: str) -> Path:
    home = Path(os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    return home / "master_seats" / (re.sub(r"[^A-Za-z0-9_.@-]", "_", session_id) + ".json")


def seat(session_id: str | None) -> dict[str, object]:
    if not session_id:
        return {}
    try:
        data = json.loads(seat_path(session_id).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}  # pyright: ignore[reportUnknownVariableType]


def record_seat(session_id: str, slug: str, name: str) -> None:
    target = seat_path(session_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"slug": slug, "name": name}))


def bound(session_id: str | None, environ: Mapping[str, str] | None = None) -> tuple[str, str]:
    """The swarm and the name this session works under: its launch variables, else the master seat it took by hand."""
    env = os.environ if environ is None else environ
    slug, name = env.get("AGENTIHOOKS_SWARM", ""), env.get("AGENTIHOOKS_AGENT_NAME", "")
    if slug and name:
        return slug, name
    taken = seat(session_id)
    return str(taken.get("slug") or ""), str(taken.get("name") or "")


def is_master(session_id: str | None = None) -> bool:
    if os.environ.get("AGENTIHOOKS_SWARM") and MASTER_TASK.fullmatch(str(os.environ.get("AGENTIHOOKS_SWARM_TASK"))):
        return True
    return bool(session_id) and seat_path(session_id).is_file()


def path(session_id: str) -> Path:
    home = Path(os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    return home / "master_coding" / (re.sub(r"[^A-Za-z0-9_.@-]", "_", session_id) + ".json")


def observe(session_id: str | None, prompt: str | None, typed: bool, now: float | None = None) -> str:
    """Open or close the window on the operator's typed phrase in the master pane; returns open, closed or ''."""
    if not (session_id and typed and is_master(session_id)):
        return ""
    if CLOSE.search(str(prompt)):
        close(session_id)
        return "closed"
    if not OPEN.search(str(prompt)):
        return ""
    path(session_id).parent.mkdir(parents=True, exist_ok=True)
    path(session_id).write_text(json.dumps({"at": time.time() if now is None else now}))
    return "open"


def close(session_id: str | None) -> None:
    if session_id:
        path(session_id).unlink(missing_ok=True)


def opened_for_blockers(session_id: str) -> bool:
    try:
        data = json.loads(path(session_id).read_text())
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("reason") == "blockers")  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]


def is_open(session_id: str) -> bool:
    return bool(session_id) and is_master(session_id) and path(session_id).is_file()


def closed_in_window(value: str, cwd: Path) -> bool:
    """Credential files stay closed even while the window is open."""
    target = (cwd / Path(value).expanduser()).resolve()
    return bool(CREDENTIALS.search(str(target))) and not str(target).endswith(TEMPLATES)


def asks_operator(tool_name: str, session_id: str | None) -> bool:
    """Whether a permission prompt for this tool may reach the operator: always unbound, bound only after operator on."""
    from hooks.context.operator_mode import _heard

    return tool_name in PERMISSION_TOOLS and _heard(session_id)


def _expanded(name: str) -> str:
    return os.path.expandvars(os.path.expanduser(name))


def _text(source: Path) -> str:
    """The text of a regular file, or nothing for a word that names none: a shell guard that raises lets the call run."""
    try:
        return source.read_bytes().decode("latin-1") if source.is_file() else ""
    except (OSError, ValueError):
        return ""


def _files(words: set[str], cwd: str, folders: set[tuple[str, ...]]) -> list[str]:
    """The text of every file the words name, bare, as a pattern or behind a field, an option or a redirection, looked
    up in the working directory and in each folder the command changes to."""
    names = words | {word[mark.end() :] for word in words for mark in FILE_MARKS.finditer(word)}
    bases = {Path(cwd, *map(_expanded, folder)) for folder in folders | {()}}
    sources = {base / _expanded(name) for base in bases for name in names}
    return [_text(Path(found)) for source in sources for found in (source, *glob(str(source)))]


def _changes_protection(command: str, cwd: str) -> bool:
    """Whether a command that calls gh api graphql holds a ruleset or branch protection mutation in its own text, which
    covers heredocs and pipes, or in a file it names."""
    pieces = SHELL_BREAKS.split(command)
    try:
        calls = located(command)
    except ValueError:
        calls = [(pieces, list[str]())]
    if not any(_is_graphql(words) for words, _ in calls):
        return False
    words = {word for found, _ in calls for word in found}
    texts = _files(words | set(pieces), cwd, {tuple(folders) for _, folders in calls})
    return any(PROTECTION_MUTATION.search(text) for text in (command, *words, *texts))


def _is_graphql(words: list[str]) -> bool:
    """Whether a simple command calls gh api graphql, behind a launcher such as xargs too."""
    calls = [words[at + 1 :] for at, word in enumerate(words) if Path(word).name == "gh"]
    return any(call[:1] == ["api"] and any(map(GRAPHQL.search, call)) for call in calls)


def protection_refusal(payload: dict[str, Any]) -> str:
    command = str((payload.get("tool_input") or {}).get("command"))
    if not is_master(payload.get("session_id")):
        return ""
    changes = PROTECTION.search(command) or _changes_protection(command, str(payload.get("cwd") or ""))
    return PROTECTION_REFUSAL if changes else ""
