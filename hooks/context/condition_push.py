"""Whether a git push in a shell command lands a condition file on a default branch, where hooks read it live."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Iterable
from importlib import import_module
from pathlib import Path
from typing import Any

EVERY_BRANCH = frozenset({"--all", "--branches", "--mirror"})
COMMITS = re.compile(r"\bgit\b[^\n;&|]*\bcommit\b")
APP_WRAPPER = re.compile(r"\S*python[\d.]*\s+-m\s+scripts\.github_app_cli\s+exec\s+(?:--\s+)?")
UNREAD = re.compile(r"[$`*]")
CONDITION_FILE = re.compile(r"(?:^|[\"/])conditions/", re.MULTILINE)


def lands(command: str, cwd: str | None, defaults: Callable[[Path], frozenset[str]], named: bool) -> bool:
    """Whether a push in *command* writes a default branch and carries a condition file.

    A push beside a condition path the command names counts, and so does one whose changes cannot be read.
    """
    parser: Any = import_module("scripts.gates.one_push")
    try:
        calls: Iterable[tuple[str, Path, list[str]]] = parser.actions(APP_WRAPPER.sub("", command), cwd)
        for kind, where, args in calls:
            landings = _landings(where, args, parser.positionals(args), defaults(where)) if kind == "push" else ()
            for source, base in landings:
                if named or _carries(where, source, base, bool(COMMITS.search(command))):
                    return True
    except (OSError, RuntimeError, ValueError):
        return True
    return False


def _read(where: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _landings(where: Path, args: list[str], words: list[str], defaults: frozenset[str]) -> set[tuple[str, str]]:
    """Each source the push sends with the default branch it writes."""
    from scripts.ci_lab.remote import checkout

    if EVERY_BRANCH.intersection(args):
        local = _read(where, "for-each-ref", "--format=%(refname:short)", "refs/heads")
        return {(name, name) for name in defaults if local is None or name in local.split()}
    relayed = set(checkout.relayed(args)) if words[:1] == [checkout.REMOTE] else None
    found: set[tuple[str, str]] = set()
    for source, ends in [_refspec(where, spec, defaults) for spec in words[1:]] or [_bare(where)]:
        found |= {(source, end) for end in (ends if relayed is None else relayed) & defaults}
    return found


def _bare(where: Path) -> tuple[str, set[str]]:
    """What a push with no refspec sends: the current branch, to its own name or its upstream."""
    upstream = _read(where, "rev-parse", "--abbrev-ref", "@{upstream}") or ""
    return "HEAD", {_read(where, "branch", "--show-current") or "", upstream.partition("/")[2]}


def _refspec(where: Path, spec: str, defaults: frozenset[str]) -> tuple[str, set[str]]:
    """What one refspec sends and the branches it may write: every known default when its end cannot be read."""
    source, _, end = spec.lstrip("+").rpartition(":")
    if end in ("HEAD", "@"):
        return source or "HEAD", {_read(where, "branch", "--show-current") or ""}
    if end and not UNREAD.search(end):
        return source or end, {end.removeprefix("refs/heads/")}
    held = {name for name in defaults if _read(where, "rev-parse", "--verify", f"refs/remotes/origin/{name}")}
    return source or "HEAD", held or set(defaults)


def _carries(where: Path, source: str, base: str, commits: bool) -> bool:
    """Whether the push changes a file in a conditions folder; a command that also commits brings its working tree."""
    listed = [_read(where, "diff", "--name-only", "--no-renames", f"origin/{base}...{source}")]
    if commits:
        listed.append(_read(where, "diff", "--name-only", "--no-renames", "HEAD"))
        listed.append(_read(where, "ls-files", "--others", "--exclude-standard", "--full-name", ":/"))
    return any(names is None or CONDITION_FILE.search(names) for names in listed)
