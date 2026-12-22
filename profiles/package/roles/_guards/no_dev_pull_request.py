"""Refuses a pull request into dev from a swarm master or slave session and its sub agents, in the repositories whose dev
takes a direct push. A pull request into any other branch, from any other session or into any other repository passes,
and so does a call whose base the guard cannot read."""

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

DIRECT = frozenset({"agentihooks", "agentihooks-bundle"})
BASE = "dev"
SLAVE_TASK = re.compile(r"slave(?:-\d+)?")
MCP_CREATE = re.compile(r"mcp__.*create_pull_request")
REMOTE = re.compile(r"github\.com[\w.-]*[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$")
PULLS = re.compile(r"(?:https://api\.github\.com)?/?repos/([^/]+/[^/]+)/pulls/?(?:\?.*)?")
GRAPHQL_BASE = re.compile(r"baseRefName\s*:\s*\\?[\"'](?:refs/heads/)?dev\\?[\"']")
PLACEHOLDER = "{owner}/{repo}"
FIELDS = ("-f", "--raw-field", "-F", "--field")
REASON = (
    'BLOCKED: the operator ruled "No pull request, no merge queue" for work on dev. Push the branch, run its checks '
    "with gh workflow run proofs.yml --ref BRANCH -f proof=type-gate, then the same with -f proof=semgrep and "
    "-f proof=tests; in a repository without proofs.yml its own checks. When they are green on that head, rebase on "
    "origin/dev and git push origin HEAD:dev. A pull request into main, master or v1 stays open to you."
)


def values(args: list[str], *names: str) -> list[str]:
    """Every value the named options take: as the next word, after an equals sign, or attached to a short option."""
    found: list[str] = []
    for index, word in enumerate(args):
        for name in names:
            if word == name:
                found += args[index + 1 : index + 2]
            elif word.startswith(f"{name}="):
                found.append(word[len(name) + 1 :])
            elif not name.startswith("--") and word.startswith(name):
                found.append(word[len(name) :])
    return found


def checkout_repository(cwd: Path) -> str:
    """The owner and name of the checkout's origin on GitHub, empty when it has none."""
    try:
        shown = subprocess.run(
            ["git", "-C", str(cwd), "remote", "get-url", "origin"], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    found = REMOTE.search(shown.stdout.strip())
    return found[1] if found else ""


def _named(repository: str) -> str:
    return "/".join(repository.removesuffix(".git").rstrip("/").split("/")[-2:])


def _read(name: str, cwd: Path) -> str:
    try:
        return (cwd / Path(name).expanduser()).read_text()
    except (OSError, ValueError):
        return ""


def _file_base(name: str, cwd: Path) -> str:
    try:
        body = json.loads(_read(name, cwd))
    except ValueError:
        return ""
    return str(body.get("base", "")) if isinstance(body, dict) else ""


def _api(args: list[str], cwd: Path) -> tuple[str, str] | None:
    fields = dict(field.split("=", 1) for field in values(args, *FIELDS) if "=" in field)
    if "graphql" in args:
        files = values(args, "--input") + [value[1:] for value in fields.values() if value.startswith("@")]
        query = " ".join([*args, *(_read(name, cwd) for name in files)])
        creates = "createPullRequest" in query
        based = GRAPHQL_BASE.search(query) or BASE in {fields.get("base"), fields.get("baseRefName")}
        return (BASE if based else "", "") if creates else None
    path = next((found for word in args if (found := PULLS.fullmatch(word))), None)
    inputs = values(args, "--input")
    method = (values(args, "-X", "--method") or ["POST" if fields or inputs else "GET"])[-1]
    if path is None or method.upper() != "POST":
        return None
    base = fields.get("base") or next((_file_base(name, cwd) for name in inputs), "")
    return base, "" if path[1] == PLACEHOLDER else path[1]


def _command_opens(command: str, cwd: Path) -> Iterator[tuple[str, str, Path]]:
    from hooks.context.shell_commands import located

    for tokens, folders in located(command):
        if Path(tokens[0]).name != "gh":
            continue
        here = cwd.joinpath(*(Path(os.path.expandvars(folder)).expanduser() for folder in folders))
        args = tokens[1:]
        repository = _named((values(args, "-R", "--repo") or [os.environ.get("GH_REPO", "")])[-1])
        words = args[2:] if args[:1] in (["-R"], ["--repo"]) else args[1:] if args and args[0].startswith("-") else args
        if words[:2] in (["pr", "create"], ["pr", "new"]):
            yield (values(words, "-B", "--base") or [""])[-1], repository, here
        elif words[:1] == ["api"] and (found := _api(words[1:], here)):
            yield found[0], found[1] or repository, here


def opens(payload: dict[str, Any]) -> Iterator[tuple[str, str, Path]]:
    """The base branch, the named repository and the folder of each pull request the call opens."""
    tool, inputs = str(payload.get("tool_name", "")).lower(), payload.get("tool_input") or {}
    cwd = Path(payload.get("cwd") or os.getcwd())
    if MCP_CREATE.fullmatch(tool):
        yield str(inputs.get("base", "")), f"{inputs.get('owner', '')}/{inputs.get('repo', '')}", cwd
    elif tool == "bash":
        yield from _command_opens(str(inputs.get("command") or ""), cwd)


def is_slave() -> bool:
    """Whether this session, or the one whose sub agent it is, holds a slave seat of a swarm."""
    task = os.environ.get("AGENTIHOOKS_SWARM_TASK", "")
    return bool(os.environ.get("AGENTIHOOKS_SWARM") and SLAVE_TASK.fullmatch(task))


def deny_reason(payload: dict[str, Any]) -> str:
    """The refusal for a pull request into a dev that takes a direct push, empty for every other call."""
    from hooks.context import master_coding

    if not (master_coding.is_master(str(payload.get("session_id") or "")) or is_slave()):
        return ""
    for base, repository, here in opens(payload):
        name = (repository or checkout_repository(here)).lower().rpartition("/")[2]
        if base.removeprefix("refs/heads/") == BASE and name in DIRECT:
            return REASON
    return ""


def main() -> int:
    try:
        reason = deny_reason(json.load(sys.stdin))
    except ValueError:
        return 0
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0
