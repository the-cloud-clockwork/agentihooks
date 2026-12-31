"""Hold a landing on dev while a stop of landings runs: a typed push that writes dev, which `swarm land` is judged as
too, and a typed merge of a pull request. The record is read only for such a command, a session with no agent name is
never held, and a store that fails lets the landing through."""

import os
import re
import subprocess
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path, PurePosixPath
from typing import Any

from hooks.context.shell_commands import _endpoint  # pyright: ignore[reportPrivateUsage]

LANDS = re.compile(r"\bpush\b|\bapi\b")
MERGE = re.compile(r"/?repos/([^/]+/[^/]+)/pulls/\d+/merge")
PUT = re.compile(r"(?:-X=?|--method=)?PUT", re.IGNORECASE)
MUTATION = "mergePullRequest"


SAFE_PUSH_OPTIONS = frozenset(
    {
        "-u",
        "--set-upstream",
        "-f",
        "--force",
        "--force-with-lease",
        "--atomic",
        "--no-verify",
        "--porcelain",
        "-v",
        "--verbose",
        "-q",
        "--quiet",
        "--progress",
        "--no-progress",
        "--thin",
        "--no-thin",
        "--delete",
        "-d",
        "-o",
        "--push-option",
    }
)
PROTECTED = frozenset({"dev", "main", "master"})


def _configured(command: str) -> bool:
    identity: Any = import_module("scripts.gates.identity")
    for words in identity.simple_commands(command):
        index = identity.program_index(words)
        if index is None or PurePosixPath(words[index]).name != "git" or "push" not in words[index + 1 :]:
            continue
        if any(word.startswith("GIT_") and "=" in word for word in words[:index]):
            return True
        rest = words[index + 1 :]
        while rest and rest[0] != "push":
            if rest[0] != "-C" or len(rest) < 2:
                return True
            rest = rest[2:]
    return False


def _own_push(path: Path, args: list[str]) -> bool:
    naming: Any = import_module("scripts.swarm.naming")
    one_push: Any = import_module("scripts.gates.one_push")
    if any(word.startswith("-") and word.partition("=")[0] not in SAFE_PUSH_OPTIONS for word in args):
        return False
    current = one_push.git(path, "branch", "--show-current").stdout.strip()
    if (
        not current
        or current in PROTECTED
        or not naming.parse(os.environ.get("AGENTIHOOKS_AGENT_NAME"))
        or not naming.is_worktree(current, os.environ)
        or one_push.written(path, args) != {current}
    ):
        return False
    remote, *specs = one_push.positionals(args) or ["origin"]
    if any(spec.count(":") > 1 or spec.endswith(":") for spec in specs):
        return False
    mirrored = one_push.git(path, "config", "--bool", "--get", f"remote.{remote}.mirror")
    if mirrored.returncode not in (0, 1) or mirrored.stdout.strip() not in ("", "false"):
        return False
    if not specs:
        configured = one_push.git(path, "config", "--get-all", f"remote.{remote}.push")
        default = one_push.git(path, "config", "--get", "push.default")
        if (
            configured.returncode != 1
            or default.returncode not in (0, 1)
            or default.stdout.strip() not in ("", "simple", "current")
        ):
            return False
        for key in ("remote.pushDefault", f"branch.{current}.pushRemote", f"branch.{current}.remote"):
            found = one_push.git(path, "config", "--get", key)
            if found.returncode not in (0, 1) or found.stdout.strip() not in ("", "origin"):
                return False
    return True


def _repositories(path: Path, args: list[str]) -> list[str]:
    from scripts.ci_lab.remote import checkout

    one_push: Any = import_module("scripts.gates.one_push")
    remote = (one_push.positionals(args) or ["origin"])[0]
    if remote == checkout.REMOTE:
        remote = "origin"
    urls = (
        [remote]
        if "/" in remote
        else one_push.git(path, "remote", "get-url", "--push", "--all", remote).stdout.splitlines()
    )
    repositories: list[str] = []
    for url in urls:
        found = one_push.GITHUB_RE.search(url)
        repositories.append(f"{found.group(1)}/{found.group(2)}".lower() if found else "")
    return repositories or [""]


def _pushes(command: str, cwd: str) -> Iterator[tuple[Path, list[str]]]:
    one_push: Any = import_module("scripts.gates.one_push")
    here = Path(cwd)
    assigned: dict[str, str] = {}
    for words in one_push.simple_commands(command):
        index = one_push.program_index(words)
        if index is None or words[index] in one_push.DECLARES:
            for name, value in (word.split("=", 1) for word in words if one_push.ASSIGNED.fullmatch(word)):
                assigned[name] = one_push.expand(value, assigned)
            continue
        program, rest = PurePosixPath(words[index]).name, words[index + 1 :]
        if program in ("cd", "pushd") and (dirs := [word for word in rest if word == "-" or not word.startswith("-")]):
            here /= Path("$OLDPWD" if dirs[0] == "-" else one_push.expand(dirs[0], assigned)).expanduser()
        elif program == "git":
            where, args = one_push._git_args(here, [one_push.expand(word, assigned) for word in rest])
            if args[:1] == ["push"] and not {"--dry-run", "-n"}.intersection(args):
                yield where, args[1:]


def _pushed(command: str, cwd: str) -> Iterator[str]:
    if _configured(command):
        yield ""
        return
    for here, args in _pushes(command, cwd):
        repositories = _repositories(here, args)
        if "" in repositories or not _own_push(here, args):
            yield from repositories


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
    """The refusal of the running stop for one of the repositories; a store that fails holds nobody."""
    from scripts.storage.errors import StoreError
    from scripts.swarm import landing_stop, store

    base: Any = import_module("scripts.gates.base")
    who = base.Who.from_env()
    if not (repositories and who.name):
        return ""
    try:
        stop = landing_stop.current(store.redis_client(), landing_stop.now_ms())
    except StoreError:
        return ""
    held = (landing_stop.refusal(stop, repository, (who.name, who.task)) for repository in repositories)
    return next(filter(None, held), "")


def checked(payload: dict[str, Any]) -> str:
    tool_input: dict[str, Any] = payload.get("tool_input") or {}
    command = str(tool_input.get("command") or "")
    if payload.get("tool_name") != "Bash" or not LANDS.search(command):
        return ""
    try:
        cwd = Path(str(payload.get("cwd") or ".")) / str(tool_input.get("workdir") or "")
        landed = [*_pushed(command, str(cwd)), *_merged(command)]
    except (OSError, ValueError, subprocess.SubprocessError):
        landed = [""]
    return _held(landed)


def merge(url: str) -> str:
    """Why a typed merge of the pull request into dev waits, or nothing."""
    from scripts.swarm import landing_stop

    found = landing_stop.PULL.match(url)
    return _held([found[1]] if found else [])
