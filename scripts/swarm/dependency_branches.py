import json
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


def recorded_branch(dependency: dict[str, Any], origin: str) -> str:
    for repository, branch in cast(dict[str, str], dependency.get("repository_branches") or {}).items():
        if repository_key(repository) == origin:
            return branch
    recorded = dependency.get("branch_repo") or ""
    if recorded and repository_key(recorded) != origin:
        return ""
    return dependency.get("branch") or ""


def _comparison(origin: str, branch: str) -> dict[str, Any]:
    remote = parse(origin)
    response = github_reads.rest(
        "stacked-dependency-branch",
        ["api", "--hostname", remote.host, f"repos/{remote.path}/compare/dev...{quote(branch, safe='')}"],
        capture_output=True,
        text=True,
        check=True,
        timeout=READ_SECONDS,
    )
    comparison = json.loads(response.stdout)
    return cast(dict[str, Any], comparison) if isinstance(comparison, dict) else {}


@lru_cache(maxsize=256)
def ahead(origin: str, branch: str, window: int) -> bool:
    try:
        count = _comparison(origin, branch).get("ahead_by")
        return type(count) is int and count > 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


@lru_cache(maxsize=256)
def commits_ahead(origin: str, branch: str, window: int) -> tuple[int, ...] | None:
    """When each commit of the branch that dev lacks was written, in milliseconds: the author time, which a rebase
    keeps. Empty with no origin or a branch not on it, None when GitHub gave no answer."""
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
    if not dependency.get("branch") and not dependency.get("repository_branches"):
        return False
    window = int(time.monotonic() // FRESH_SECONDS)
    repositories = cast(list[str], task.get("repositories") or [])
    origins = (
        tuple(repository_key(repository) for repository in repositories)
        if repositories
        else (default_origin(slug, window),)
    )
    return all(
        origin and (branch := recorded_branch(dependency, origin)) and ahead(origin, branch, window)
        for origin in origins
    )
