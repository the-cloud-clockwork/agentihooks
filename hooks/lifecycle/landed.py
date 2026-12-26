"""Remove the GitHub branch of landed work: a published branch goes once dev holds the patch of each of its commits.

A landing rebases, so dev gets the work under other hashes and the published head never becomes an ancestor of dev.
"""

import json
import re
import subprocess
from pathlib import Path

from hooks.lifecycle.gitstate import git

BASE = "refs/heads/dev"
PROTECTED = frozenset({"dev", "main", "master", "v1"})
NOT_WORK = ("gh-readonly-queue/", "diffcheck/")
GITHUB = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$")
PULL_LIMIT = 1000
TIMEOUT_S = 300
LANDED = "its work is on dev"
REMOVED = "removed from GitHub, its work is on dev"


class Unread(RuntimeError):
    """What the judgement needs could not be read, so every branch stays."""


def _read(primary: Path, *args: str) -> str:
    done = git(primary, *args, timeout=TIMEOUT_S)
    if done.returncode:
        raise Unread(f"git {args[0]} failed: {done.stderr.strip()[:200]}")
    return done.stdout


def _open_pulls(primary: Path) -> set[str]:
    """Return the head and base branch names of every open pull request."""
    named = GITHUB.search(git(primary, "config", "--get", "remote.origin.url").stdout.strip())
    if named is None:
        raise Unread("origin is not on GitHub")
    argv = ["gh", "pr", "list", "-R", named[1], "--state", "open", "--limit", str(PULL_LIMIT)]
    argv += ["--json", "headRefName,baseRefName"]
    done = subprocess.run(argv, cwd=primary, capture_output=True, text=True, timeout=TIMEOUT_S)
    if done.returncode:
        raise Unread("GitHub did not name the open pull requests")
    rows = json.loads(done.stdout)
    if len(rows) >= PULL_LIMIT:
        raise Unread("GitHub named only part of the open pull requests")
    return {name for row in rows for name in row.values()}


def _heads(primary: Path, names: list[str]) -> tuple[str, dict[str, str]]:
    """Return the default branch and the head of dev and of each named branch the remote lists."""
    refs = [BASE, *(f"refs/heads/{name}" for name in names)]
    listed = _read(primary, "ls-remote", "--symref", "origin", "HEAD", *refs)
    default, heads = "", {}
    for value, ref in (line.split("\t") for line in listed.splitlines()):
        if value.startswith("ref: "):
            default = value.removeprefix("ref: refs/heads/")
        elif ref in refs:
            heads[ref.removeprefix("refs/heads/")] = value
    if "dev" not in heads:
        raise Unread("origin lists no dev branch")
    return default, heads


def judge(primary: Path, dev: str, tip: str) -> str:
    """Return LANDED when dev holds the patch of each commit of the tip, else why the branch stays."""
    if _read(primary, "rev-list", "-n1", "--merges", tip, f"^{dev}"):
        return "kept: it holds a merge commit"
    missing = [line for line in _read(primary, "cherry", dev, tip).splitlines() if not line.startswith("- ")]
    return "kept: it holds work that is not on dev" if missing else LANDED


def _delete(primary: Path, name: str, tip: str) -> str:
    """Delete the branch unless it left the head that was judged."""
    ref = f"refs/heads/{name}"
    done = git(primary, "push", "--quiet", f"--force-with-lease={ref}:{tip}", "origin", f":{ref}", timeout=TIMEOUT_S)
    return f"kept: the delete was refused: {done.stderr.strip()[:200]}" if done.returncode else REMOVED


def _judged(primary: Path, names: list[str], act: bool) -> dict[str, str]:
    pulls = _open_pulls(primary)
    default, heads = _heads(primary, names)
    said: dict[str, str] = {}
    for name in names:
        if name in PROTECTED or name == default or name.startswith(NOT_WORK):
            said[name] = "kept: protected"
        elif name not in heads:
            said[name] = "not on GitHub"
        elif name in pulls:
            said[name] = "kept: an open pull request uses it"
    asked = [name for name in names if name not in said]
    if asked:
        tips = sorted({heads[name] for name in asked})
        _read(primary, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "origin", heads["dev"], *tips)
    for name in asked:
        said[name] = judge(primary, heads["dev"], heads[name])
        if act and said[name] == LANDED:
            said[name] = _delete(primary, name, heads[name])
    return {name: said[name] for name in names}


def drop(primary: Path, names: list[str], act: bool) -> dict[str, str]:
    """Say for each named branch whether its work is on dev, and with act delete the ones whose work is."""
    try:
        return _judged(primary, names, act)
    except (Unread, OSError, ValueError, subprocess.SubprocessError) as error:
        return dict.fromkeys(names, f"kept: {error}")


def published(tree: Path) -> list[str]:
    """Return the branch names a worktree publishes under: its own and the one of origin it follows."""
    branch = git(tree, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    if not branch:
        return []
    followed = git(tree, "for-each-ref", "--format=%(upstream)", f"refs/heads/{branch}").stdout.strip()
    names = [branch, followed.removeprefix("refs/remotes/origin/")]
    return [name for name in dict.fromkeys(names) if name and name not in PROTECTED and not name.startswith("refs/")]


def unshared(primary: Path, names: list[str]) -> list[str]:
    """Return the names no worktree that is left stands on or follows."""
    listed = _read(primary, "worktree", "list", "--porcelain").splitlines()
    trees = [Path(line.removeprefix("worktree ")) for line in listed if line.startswith("worktree ")]
    held = {name for tree in trees if tree.is_dir() for name in published(tree)}
    return [name for name in names if name not in held]
