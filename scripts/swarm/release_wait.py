"""Hold a task's claim until its repository carries a release newer than the tag it names."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts.swarm import timing
from scripts.tick.deadline import Deadline

if TYPE_CHECKING:
    from scripts.swarm.ledger_events import Mail
    from scripts.swarm.store import SwarmConfig

FIELD = "after_release"
SOURCE = "release"
ALERT = "The release tag lookup for {repo} failed: {why}. Tasks {tasks} stay held for a newer release until it works."
VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
RELEASED = (
    "Release {tag} is out from dev gate run {run_id} of Tests: {url}. "
    "Check that the hub, controller and hive images rolled out to {tag}."
)
UNREAD = (
    "Dev gate run {run_id} of Tests promoted dev, but the release tag lookup failed: {url}. "
    "Check the newest release and that the hub, controller and hive images rolled out to it."
)
HOST = "github.com"
SECONDS = 15
FAILURES = (OSError, subprocess.SubprocessError, TimeoutError, ValueError, KeyError, TypeError)


PASS: ContextVar[dict[tuple[str, str], list[str]] | None] = ContextVar("release_tags_pass", default=None)


@contextmanager
def one_pass() -> Iterator[None]:
    """Keep each repository's tags after their first good read until the block ends."""
    token = PASS.set({})
    try:
        yield
    finally:
        PASS.reset(token)


def version(tag: str) -> tuple[int, ...] | None:
    """The three release numbers of a stable tag, None for any other tag."""
    match = VERSION_RE.fullmatch(tag)
    return tuple(int(part) for part in match.groups()) if match else None


def newer(tags: list[str], floor: str) -> bool:
    """Whether any stable tag is newer than the floor tag."""
    base = version(floor)
    return base is not None and any((found := version(tag)) is not None and found > base for tag in tags)


def newest(found: list[str]) -> str:
    """The newest stable tag among the tags, '' when none is stable."""
    return max((tag for tag in found if version(tag)), key=lambda tag: version(tag) or (), default="")


def repository(config: SwarmConfig) -> str:
    """The swarm's GitHub owner and name: its stored repository origin, else the origin its checkout's git config
    names, empty when neither is on GitHub."""
    from scripts.hive.daemon import origin

    host, _, name = (config.repo_origin or origin(Path(config.repo))).partition("/")
    return name if host == HOST else ""


def tags(config: SwarmConfig) -> list[str]:
    """The repository's tag names, read once inside ``one_pass``, empty when the lookup failed."""
    kept, key = PASS.get(), (config.repo_origin, config.repo)
    if kept is not None and key in kept:
        return kept[key]
    found, why = lookup(config)
    if kept is not None and not why:
        kept[key] = found
    return found


def lookup(config: SwarmConfig) -> tuple[list[str], str]:
    """The repository's tags read through the GitHub API, a failed read retried once, and why it failed or ''."""
    name = repository(config)
    if not name:
        return [], f"{config.repo} names no GitHub repository"
    found, why = _attempt(name)
    return (found, why) if not why else _attempt(name)


def _attempt(name: str) -> tuple[list[str], str]:
    """One bounded API read of the repository's tags, and why it failed or ''."""
    from scripts.tick.adapters.github import GitHubSourceControl

    try:
        found = GitHubSourceControl(name, Path.cwd(), "dev").tags(deadline=Deadline.after(SECONDS))
    except FAILURES as exc:
        return [], str(exc) or type(exc).__name__
    return [tag.name for tag in found], ""


def alert_pass(slug: str, config: SwarmConfig, ledger: Any, doc: dict[str, Any]) -> list[str]:
    """Raise one release alert when tasks wait on a release and the tag lookup fails."""
    held = [t["id"] for t in doc.get("tasks") or [] if t.get(FIELD) and t.get("state") != "done"]
    live = any(a.get("source") == SOURCE and a.get("state") != "done" for a in doc.get("alerts") or [])
    if not held or live:
        return []
    why = lookup(config)[1]
    if not why:
        return []
    ledger.raise_alert(slug, SOURCE, ALERT.format(repo=config.repo, why=why, tasks=", ".join(held)))
    return [f"raised the release alert: the tag lookup for {config.repo} failed"]


def checker(config: SwarmConfig) -> Callable[[dict[str, Any]], bool]:
    """A check that a task's release floor has a newer tag, reading the tags at most once."""
    known: list[str] | None = None

    def released(task: dict[str, Any]) -> bool:
        nonlocal known
        floor = task.get(FIELD)
        if not floor:
            return True
        if known is None:
            known = timing.timed(tags, config)
        return newer(known, floor)

    return released


def announce(mail: Mail, config: SwarmConfig, run_id: int, url: str) -> list[str]:
    """Tell the master seat once per release tag that a green promotion published it, once per run when the tags
    cannot be read, and nothing for a repository not on GitHub or with no stable tag."""
    if not repository(config):
        return []
    found, why = lookup(config)
    tag = newest(found)
    if not tag and not why:
        return []
    key, text = (f"release-{tag}", RELEASED) if tag else (f"promotion-green-{run_id}", UNREAD)
    if not mail.send(key, mail.master, text.format(tag=tag, run_id=run_id, url=url)):
        return []
    return [f"told the master to check the rollout of {tag or f'dev gate run {run_id}'}"]
