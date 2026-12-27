"""Hold a landing on dev while a stop of landings runs: a typed push that writes dev, which `swarm land` is judged as
too, and a typed merge of a pull request. The record is read only for such a command, a session with no agent name is
never held, and a store that fails lets the landing through."""

import re
import subprocess
from collections.abc import Iterator
from importlib import import_module
from pathlib import PurePosixPath
from typing import Any

from hooks.context.shell_commands import _endpoint  # pyright: ignore[reportPrivateUsage]

LANDS = re.compile(r"\bpush\b|\bapi\b")
MERGE = re.compile(r"/?repos/([^/]+/[^/]+)/pulls/\d+/merge")
PUT = re.compile(r"(?:-X=?|--method=)?PUT", re.IGNORECASE)
MUTATION = "mergePullRequest"
EVERY_BRANCH = frozenset({"--all", "--branches", "--mirror"})


def _pushed(command: str, cwd: str) -> Iterator[str]:
    """The repository of each push that writes dev on GitHub; a push the lab relays writes the one of origin."""
    from scripts.ci_lab.remote import checkout

    one_push: Any = import_module("scripts.gates.one_push")
    for kind, here, args in one_push.actions(command, cwd):
        if kind != "push" or not (EVERY_BRANCH.intersection(args) or "dev" in one_push.written(here, args)):
            continue
        relayed = one_push.positionals(args)[:1] == [checkout.REMOTE]
        if repository := one_push.repo_of(here, [] if relayed else args):
            yield repository


def _merged(command: str) -> Iterator[str]:
    """The repository of each raw merge call, empty for a mutation, which names only the pull request's id."""
    identity: Any = import_module("scripts.gates.identity")
    for words in identity.simple_commands(command):
        index = identity.program_index(words)
        if index is None or PurePosixPath(words[index]).name != "gh" or words[index + 1 : index + 2] != ["api"]:
            continue
        rest = words[index + 2 :]
        found = MERGE.fullmatch(_endpoint(rest))
        if found and any(PUT.fullmatch(word) for word in rest):
            yield found[1]
        elif any(MUTATION in word for word in rest):
            yield ""


def _held(repositories: list[str]) -> str:
    """The refusal of the running stop for one of the repositories; a silent store raises, any other failure of it holds
    nobody."""
    from scripts.storage.errors import StoreError, StoreSilent
    from scripts.swarm import landing_stop, store

    base: Any = import_module("scripts.gates.base")
    who = base.Who.from_env()
    if not (repositories and who.name):
        return ""
    try:
        redis = store.redis_client()
        now = landing_stop.now_ms()
        held = (landing_stop.refusal(redis, repository, (who.name, who.task), now) for repository in repositories)
        return next(filter(None, held), "")
    except StoreSilent:
        raise
    except StoreError:
        return ""


def checked(payload: dict[str, Any]) -> str:
    """Why the typed push or raw merge call waits, or nothing; raises StoreSilent when the store does not answer."""
    tool_input: dict[str, Any] = payload.get("tool_input") or {}
    command = str(tool_input.get("command") or "")
    if payload.get("tool_name") != "Bash" or not LANDS.search(command):
        return ""
    try:
        landed = [*_pushed(command, str(payload.get("cwd") or "")), *_merged(command)]
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    return _held(landed)


def merge(url: str) -> str:
    """Why a typed merge of the pull request into dev waits, or nothing."""
    from scripts.storage.errors import StoreSilent
    from scripts.swarm import landing_stop

    found = landing_stop.PULL.match(url)
    try:
        return _held([found[1]] if found else [])
    except StoreSilent:
        return ""
