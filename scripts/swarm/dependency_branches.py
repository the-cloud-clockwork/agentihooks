import json
import re
import subprocess
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

from scripts.forge.remote import parse
from scripts.swarm import engine_migration, github_reads, stack, store

FRESH_SECONDS = 30
READ_SECONDS = 2


@lru_cache(maxsize=256)
def default_origin(slug: str, window: int) -> str:
    if not slug:
        return ""
    try:
        return stack.repo_key(engine_migration.repo_origin(store.connect(), slug))  # pyright: ignore[reportUnknownMemberType]
    except (OSError, ValueError, store.SwarmError, *store.store_errors()):
        return ""


def repository_key(repository: str) -> str:
    return stack.origin_key(repository) if Path(repository).is_absolute() else stack.repo_key(repository)


def _located(repository: str, home: str) -> str:
    """The origin of a recorded repository; on a host without that checkout, the one the swarm's owner keeps under the
    checkout's name."""
    return repository_key(repository) or f"{home.rpartition('/')[0]}/{Path(repository).name.lower()}"


@lru_cache(maxsize=1)
def registered_origins(window: int) -> frozenset[str] | None:
    """The repositories the hives registered, or None when the store gives no answer."""
    from scripts.hive import registry

    try:
        records = registry.hives(store.connect().redis)
    except (OSError, ValueError, store.SwarmError, *store.store_errors()):
        return None
    return frozenset(name.lower() for record in records for name in cast(list[str], record.get("repos") or []))


def _territory_origins(task: dict[str, Any], home: str) -> tuple[str, ...] | None:
    """The registered repositories of the swarm's owner that open a territory entry, or None when nobody can tell; a
    name with a leading dot is a folder such as .github."""
    territory: list[str] = task.get("territory") or []
    words = [re.split(r"[\s/:]", entry.strip(), maxsplit=1)[0].lower() for entry in territory]
    named = {f"{home.rpartition('/')[0]}/{word}": None for word in words if word and not word.startswith(".")}
    if not named:
        return ()
    registered = registered_origins(int(time.monotonic() // FRESH_SECONDS))
    return None if registered is None else tuple(origin for origin in named if origin in registered)


def own_origins(task: dict[str, Any], home: str) -> tuple[str, ...]:
    """The repositories a task works in: the declared ones, else those of its recorded branches, else those its
    territory names, else its issue's, else the swarm's own, ``home``; none when the store cannot tell."""
    if declared := cast(list[str], task.get("repositories") or []):
        return tuple(repository_key(repository) for repository in declared)
    branches: dict[str, str] = task.get("repository_branches") or {}
    recorded = [*branches, task.get("branch_repo") or ""]
    if origins := tuple(dict.fromkeys(_located(repository, home) for repository in recorded if repository)):
        return origins
    named = _territory_origins(task, home)
    if named is None:
        return ()
    repository, found, _ = (task.get("issue_url") or "").partition("/issues/")
    return named or (stack.repo_key(repository) if found else home,)


def shared_branch(dependency: dict[str, Any], task: dict[str, Any], home: str) -> tuple[str, str] | None:
    """The first repository both tasks work in and the dependency's branch there."""
    found = ((origin, recorded_branch(dependency, origin)) for origin in own_origins(task, home) if origin)
    return next(((origin, branch) for origin, branch in found if branch), None)


def recorded_branch(dependency: dict[str, Any], origin: str) -> str:
    branches = cast(dict[str, str], dependency.get("repository_branches") or {})
    for repository, branch in branches.items():
        if _located(repository, origin) == origin:
            return branch
    recorded = dependency.get("branch_repo") or ""
    if repository_key(recorded) != origin if recorded else branches:
        return ""
    return dependency.get("branch") or ""


def _comparison(origin: str, branch: str) -> Any:
    remote = parse(origin)
    response = github_reads.rest(
        "stacked-dependency-branch",
        ["api", "--hostname", remote.host, f"repos/{remote.path}/compare/dev...{quote(branch, safe='')}"],
        capture_output=True,
        text=True,
        check=True,
        timeout=READ_SECONDS,
    )
    return json.loads(response.stdout)


@lru_cache(maxsize=256)
def ahead(origin: str, branch: str, window: int) -> bool:
    try:
        count = _comparison(origin, branch).get("ahead_by")
        return type(count) is int and count > 0
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return False


@lru_cache(maxsize=256)
def commits_ahead(origin: str, branch: str, window: int) -> tuple[int, ...] | None:
    """Author times in milliseconds, which a rebase keeps; None when GitHub gave no answer."""
    if not origin:
        return ()
    try:
        commits = _comparison(origin, branch)["commits"]
        return tuple(int(datetime.fromisoformat(row["commit"]["author"]["date"]).timestamp() * 1000) for row in commits)
    except subprocess.CalledProcessError as exc:
        return () if "HTTP 404" in str(exc.stderr) else None
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def delivery(task: dict[str, Any], origin: str, own: str) -> tuple[str, str]:
    """The repository and branch that hold the task's work: the recorded ones, else the holder's own branch on the
    swarm's origin."""
    if branch := task.get("branch"):
        return repository_key(task.get("branch_repo") or "") or origin, branch
    return origin, own


def published(dependency: dict[str, Any], task: dict[str, Any], slug: str) -> bool:
    """Whether the dependency has pushed work in every repository the task declares, or in one of those it works in
    when it declares none."""
    if not dependency.get("branch") and not dependency.get("repository_branches"):
        return False
    window = int(time.monotonic() // FRESH_SECONDS)
    declared = bool(task.get("repositories"))
    enough = all if declared else any
    return enough(
        bool(origin and (branch := recorded_branch(dependency, origin)) and ahead(origin, branch, window))
        for origin in own_origins(task, "" if declared else default_origin(slug, window))
    )
