"""What a git push in a shell command brings to a default branch, where hooks read condition files live."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any

from hooks.context.conditions import GATE_MESSAGE, repo_root

GIT_TIMEOUT_S = 5
CLOSED = frozenset({"main", "master"})
EVERY_BRANCH = frozenset({"--all", "--branches", "--mirror"})
COMMITS = re.compile(r"\bgit\b[^\n;&|]*\bcommit\b")
APP_WRAPPER = re.compile(r"\S*python[\d.]*\s+-m\s+scripts\.github_app_cli\s+exec\s+(?:--\s+)?")
UNREAD = re.compile(r"[$`*]")
CONDITION_FILE = re.compile(r"(?:^|/)(?:\.claude|\.agentihooks|profiles/package)/conditions/.")
FOLDERS = (
    ".claude/conditions",
    ".agentihooks/conditions",
    "profiles/package/conditions",
    "profiles/*/.claude/conditions",
    "profiles/package/roles/*/.claude/conditions",
)
CARRIES = (
    GATE_MESSAGE + " This push brings {files} to {base}. If that is already on origin/{base}, run git fetch origin and "
    "push again. If the push goes to another branch, name that branch in the command."
)
UNREADABLE = (
    "BLOCKED: the conditions gate cannot read what this push brings to {base}. Run git fetch origin as its own "
    "command, then run the same push again. If the command hides its folder, write it out: git -C <folder> push "
    "origin HEAD:{base}. A push that stays unreadable needs the operator's words."
)
TOGETHER = (
    "BLOCKED: this command commits and pushes to {base} while a condition file is changed or named. Run the git push "
    "as its own command after the commit, so the conditions gate can read what it brings."
)


def refusal(command: str, cwd: str | None, defaults: Callable[[Path], frozenset[str]], named: bool) -> str:
    """Why a push in *command* that writes a default branch is held, empty when none is.

    An unreadable push to main or master is left to the branch guard, which refuses every direct push there.
    """
    commits = bool(COMMITS.search(command))
    for where, source, base in _landings(command, cwd, defaults):
        files = _changed(where, "diff", "--name-only", "--no-renames", f"origin/{base}...{source}")
        if files:
            return CARRIES.format(files=", ".join(files[:3]), base=base)
        if commits and (named or _uncommitted(where)):
            return TOGETHER.format(base=base)
        if files is None and base not in CLOSED and _holds_conditions(where):
            return UNREADABLE.format(base=base)
    return ""


def _landings(command: str, cwd: str | None, defaults: Callable[[Path], frozenset[str]]) -> list[tuple[Path, str, str]]:
    """The folder, the source and the default branch of each push that writes one; a command nobody can parse has none."""
    parser: Any = import_module("scripts.gates.one_push")
    try:
        calls: list[tuple[str, Path, list[str]]] = list(parser.actions(APP_WRAPPER.sub("", command), cwd))
    except (OSError, RuntimeError, ValueError):
        return []
    return [
        (where, source, base)
        for kind, where, args in calls
        if kind == "push"
        for source, base in sorted(_written(where, args, parser.positionals(args), defaults(where)))
    ]


def _written(where: Path, args: list[str], words: list[str], defaults: frozenset[str]) -> set[tuple[str, str]]:
    from scripts.ci_lab.remote import checkout

    if EVERY_BRANCH.intersection(args):
        local = (_git(where, "for-each-ref", "--format=%(refname:short)", "refs/heads") or "").split()
        return {(name, name) for name in defaults.intersection(local)}
    if not words[1:] and "--tags" in args:
        return set()
    relayed = set(checkout.relayed(args)) if words[:1] == [checkout.REMOTE] else None
    found: set[tuple[str, str]] = set()
    for source, ends in [_refspec(where, spec, defaults) for spec in words[1:]] or [_bare(where)]:
        found |= {(source, end) for end in (ends if relayed is None else relayed) & defaults}
    return found


def _bare(where: Path) -> tuple[str, set[str]]:
    """What a push with no refspec writes: the current branch's own name, or its upstream where git is set to that."""
    if _git(where, "config", "--get", "push.default") in ("upstream", "tracking"):
        return "HEAD", {(_git(where, "rev-parse", "--abbrev-ref", "@{upstream}") or "").partition("/")[2]}
    return "HEAD", {_git(where, "branch", "--show-current") or ""}


def _refspec(where: Path, spec: str, defaults: frozenset[str]) -> tuple[str, set[str]]:
    """What one refspec sends and the branches it may write: every default origin has when the command hides its end."""
    source, _, end = spec.lstrip("+").rpartition(":")
    if end in ("HEAD", "@"):
        return source or "HEAD", {_git(where, "branch", "--show-current") or ""}
    if end and not UNREAD.search(end):
        return source or end, {end.removeprefix("refs/heads/")}
    return source or "HEAD", {
        name for name in defaults if _git(where, "rev-parse", "--verify", f"refs/remotes/origin/{name}")
    }


def _git(where: Path, *args: str) -> str | None:
    """What git prints, None when it fails or does not answer in time."""
    command = ["git", "-C", str(where), "-c", "core.quotePath=false", *args]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _changed(where: Path, *args: str) -> list[str] | None:
    """The condition files git lists, None when it cannot list any file."""
    listed = _git(where, *args)
    return None if listed is None else [name for name in listed.splitlines() if CONDITION_FILE.search(name)]


def _uncommitted(where: Path) -> bool:
    return bool(
        _changed(where, "diff", "--name-only", "--no-renames", "HEAD")
        or _changed(where, "ls-files", "--others", "--exclude-standard", "--full-name", ":/")
    )


def _holds_conditions(where: Path) -> bool:
    root = repo_root(where)
    return root is not None and any(folder.is_dir() for pattern in FOLDERS for folder in root.glob(pattern))
