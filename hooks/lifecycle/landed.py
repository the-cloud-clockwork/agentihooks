"""Remove the GitHub branch of landed work: a published branch goes once dev holds the patch of each of its commits.

A landing rebases, so dev gets the work under other hashes and the published head never becomes an ancestor of dev.
"""

import hashlib
import io
import json
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

BASE = "refs/heads/dev"
PROTECTED = frozenset({"dev", "main", "master", "v1"})
NOT_WORK = ("gh-readonly-queue/", "diffcheck/")
GITHUB = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$")
COMMIT = re.compile(rb"commit ([0-9a-f]{40,64})\n")
PULL_LIMIT = 1000
TIMEOUT_S = 300
LANDED = "its work is on dev"
REMOVED = "removed from GitHub, its work is on dev"


class Unread(RuntimeError):
    """What the judgement needs could not be read, so every branch stays."""


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    argv = ["git", "--no-optional-locks", "-C", str(root), *args]
    return subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT_S)


def _read(primary: Path, *args: str) -> str:
    done = _git(primary, *args)
    if done.returncode:
        raise Unread(f"git {args[0]} failed: {done.stderr.strip()[:200]}")
    return done.stdout


def _open_pulls(primary: Path) -> set[str]:
    """Return the head and base branch names of every open pull request."""
    named = GITHUB.search(_git(primary, "config", "--get", "remote.origin.url").stdout.strip())
    if named is None:
        raise Unread("origin is not on GitHub")
    argv = ["gh", "pr", "list", "-R", named[1], "--state", "open", "--limit", str(PULL_LIMIT)]
    argv += ["--json", "headRefName,baseRefName"]
    done = subprocess.run(argv, cwd=primary, capture_output=True, text=True, timeout=TIMEOUT_S)
    if done.returncode:
        raise Unread("GitHub did not name the open pull requests")
    rows: list[dict[str, str]] = json.loads(done.stdout)
    if len(rows) >= PULL_LIMIT:
        raise Unread("GitHub named only part of the open pull requests")
    return {name for row in rows for name in row.values()}


def _heads(primary: Path, names: list[str]) -> tuple[str, dict[str, str]]:
    """Return the default branch and the head of dev and of each named branch the remote lists."""
    refs = [BASE, *(f"refs/heads/{name}" for name in names)]
    listed = _read(primary, "ls-remote", "--symref", "origin", "HEAD", *refs)
    default = ""
    heads: dict[str, str] = {}
    for value, ref in (line.split("\t") for line in listed.splitlines()):
        if value.startswith("ref: "):
            default = value.removeprefix("ref: refs/heads/")
        elif ref in refs:
            heads[ref.removeprefix("refs/heads/")] = value
    if "dev" not in heads:
        raise Unread("origin lists no dev branch")
    return default, heads


def _patches(primary: Path, *commits: str) -> dict[str, str]:
    """Return the hash of the patch of each commit a log names, whitespace included and line numbers and blob names left
    out; a commit without a patch has none. git patch-id does this from git 2.39 on only."""
    shown = ["git", "--no-optional-locks", "-C", str(primary), "log", "-p", "--format=commit %H", "--no-renames"]
    argv = [
        *shown,
        "--no-ext-diff",
        "--no-textconv",
        "--full-index",
        "--binary",
        "--full-diff",
        "--no-merges",
        *commits,
    ]
    log = subprocess.run(argv, capture_output=True, check=True, timeout=TIMEOUT_S).stdout
    commit = ""
    made = defaultdict[str, Any](hashlib.sha256)
    for line in io.BytesIO(log):
        if named := COMMIT.fullmatch(line):
            commit = named[1].decode()
        elif line != b"\n" and not line.startswith((b"index ", b"@@")):
            made[commit].update(line)
    return {commit: patch.hexdigest() for commit, patch in made.items()}


def judge(primary: Path, dev: str, tip: str) -> str:
    """Return LANDED when dev holds the patch of each commit of the tip, else why the branch stays."""
    if _read(primary, "rev-list", "-n1", "--merges", tip, f"^{dev}"):
        return "kept: it holds a merge commit"
    if not (own := _read(primary, "rev-list", tip, f"^{dev}").split()):
        return LANDED
    paths = _read(primary, "log", "--format=", "--name-only", "--no-renames", "-z", tip, f"^{dev}")
    touched = [f":(top,literal){name}" for name in sorted({name.strip("\n") for name in paths.split("\0")}) if name]
    held = _patches(primary, tip, f"^{dev}")
    on_dev = set(_patches(primary, dev, f"^{tip}", "--", *touched).values())
    return LANDED if all(held.get(commit) in on_dev for commit in own) else "kept: it holds work that is not on dev"


def _delete(primary: Path, name: str, tip: str) -> str:
    """Delete the branch unless it left the head that was judged."""
    ref = f"refs/heads/{name}"
    done = _git(primary, "push", "--quiet", f"--force-with-lease={ref}:{tip}", "origin", f":{ref}")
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
        try:
            said[name] = judge(primary, heads["dev"], heads[name])
            if act and said[name] == LANDED:
                said[name] = _delete(primary, name, heads[name])
        except (Unread, OSError, ValueError, subprocess.SubprocessError) as error:
            said[name] = f"kept: {error}"
    return {name: said[name] for name in names}


def drop(primary: Path, names: list[str], act: bool) -> dict[str, str]:
    """Say for each named branch whether its work is on dev, and with act delete the ones whose work is."""
    try:
        return _judged(primary, names, act)
    except (Unread, OSError, ValueError, subprocess.SubprocessError) as error:
        return dict.fromkeys(names, f"kept: {error}")


def published(tree: Path) -> list[str]:
    """Return the branch names a worktree publishes under: its own and the one of origin it follows."""
    head = _git(tree, "symbolic-ref", "--short", "-q", "HEAD")
    if head.returncode > 1:
        raise Unread(f"the branch of {tree} cannot be read")
    if not (branch := head.stdout.strip()):
        return []
    followed = _read(tree, "for-each-ref", "--format=%(upstream)", f"refs/heads/{branch}").strip()
    names = [branch, followed.removeprefix("refs/remotes/origin/")]
    return [name for name in dict.fromkeys(names) if name and name not in PROTECTED and not name.startswith("refs/")]


def unshared(primary: Path, names: list[str]) -> list[str]:
    """Return the names no worktree that is left stands on or follows."""
    listed = _read(primary, "worktree", "list", "--porcelain").splitlines()
    trees = [Path(line.removeprefix("worktree ")) for line in listed if line.startswith("worktree ")]
    held = {name for tree in trees if tree.is_dir() for name in published(tree)}
    return [name for name in names if name not in held]
