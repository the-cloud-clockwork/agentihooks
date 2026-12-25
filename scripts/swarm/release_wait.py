"""The repository a swarm release lives in, and the release announcement sent once it is out."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from scripts.tick.deadline import Deadline

if TYPE_CHECKING:
    from scripts.swarm.ledger_events import Mail
    from scripts.swarm.store import SwarmConfig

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


def version(tag: str) -> tuple[int, ...] | None:
    """The three release numbers of a stable tag, None for any other tag."""
    match = VERSION_RE.fullmatch(tag)
    return tuple(int(part) for part in match.groups()) if match else None


def newest(found: list[str]) -> str:
    """The newest stable tag among the tags, '' when none is stable."""
    return max((tag for tag in found if version(tag)), key=lambda tag: version(tag) or (), default="")


def repository(config: SwarmConfig) -> str:
    """The swarm's GitHub owner and name: its stored repository origin, else the origin its checkout's git config
    names, empty when neither is on GitHub."""
    from scripts.hive.daemon import origin

    host, _, name = (config.repo_origin or origin(Path(config.repo))).partition("/")
    return name if host == HOST else ""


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
