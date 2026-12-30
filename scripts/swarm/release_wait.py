"""The repository a swarm release lives in, and the release announcement sent once it is out."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from scripts.tick.deadline import Deadline

if TYPE_CHECKING:
    from collections.abc import Iterator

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
HOSTS = ("github.com/", "ssh.github.com/443/", "ssh.github.com/")
SECONDS = 15
FAILURES = (OSError, subprocess.SubprocessError, TimeoutError, ValueError, KeyError, TypeError)


def version(tag: str) -> tuple[int, ...] | None:
    """The three release numbers of a stable tag, None for any other tag."""
    match = VERSION_RE.fullmatch(tag)
    return tuple(int(part) for part in match.groups()) if match else None


def newest(found: list[str]) -> str:
    """The newest stable tag among the tags, '' when none is stable."""
    return max((tag for tag in found if version(tag)), key=lambda tag: version(tag) or (), default="")


def _origins(config: SwarmConfig) -> Iterator[str]:
    """The addresses that can name the repository, the settings first: the stored origin, the one the checkout's git
    config holds, and the one git itself gives for a subfolder or a short form."""
    from scripts.hive.daemon import origin
    from scripts.swarm import stack

    yield config.repo_origin
    yield origin(Path(config.repo))
    yield stack.origin_key(config.repo)


def repository(config: SwarmConfig) -> str:
    """The swarm's GitHub owner and name by the first of its origins with a real host, empty when that host is not
    GitHub or no origin has one."""
    address = next((found for found in _origins(config) if "." in found.partition("/")[0]), "")
    return next((address.removeprefix(host) for host in HOSTS if address.startswith(host)), "")


def named_repository(config: SwarmConfig) -> str:
    """The swarm's GitHub owner and name; a ValueError says so when neither its settings nor its checkout name one."""
    name = repository(config)
    if not name:
        raise ValueError(f"{config.repo} names no GitHub repository")
    return name


def lookup(config: SwarmConfig) -> tuple[list[str], str]:
    """The repository's tags read through the GitHub API, a failed read retried once, and why it failed or ''."""
    try:
        name = named_repository(config)
    except ValueError as exc:
        return [], str(exc)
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
