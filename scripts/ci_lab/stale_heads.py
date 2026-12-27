"""The heads a repository still wants graded, and the live pull request grades that are none of them.

`OpenHeads` is the scheduler's listing port: the head of every branch, from one git listing, and only when a head looked
at is none of them, the head of every open pull request and of every plant branch of the repository, read from GitHub
through the lab App from paged listings until two readings in a row agree, never one head at a time. `repositories`
names the repositories a part of the sweep of old grades lists, `looked_at` the heads it looks for there, `stale` the grades it then retires and `listed` the line that counts them. `closing` splits the live grades a lane holds of one
head into those a closed pull request's base ends and those that stay. `branchless` names the promotion work a push
that named no branch asks for, which intake refuses and the sweep retires, and `unbranched` the line that
counts it.
"""

import subprocess
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlencode, urlsplit

import requests

from scripts.ci_lab.checks import API, HEADERS, TIMEOUT, Token
from scripts.ci_lab.git_auth import failure
from scripts.ci_lab.outcomes import UNSERVED
from scripts.ci_lab.pass_times import step
from scripts.ci_lab.queue import Job, Queue
from scripts.ci_lab.units import Priority
from scripts.ci_lab.webhooks import PLANT_PREFIX
from scripts.github_app import GitHubAppAuth

PERMISSIONS = {"contents": "read", "pull_requests": "read"}
PULLS = "pulls"
PLANTS = f"git/matching-refs/{PLANT_PREFIX.removeprefix('refs/')}"
PER_PAGE = 100
PAGES = 50
READINGS = 5

Origins = Mapping[str, Mapping[str, Any]]


def app(slug: str) -> Token:
    """Return the lab App's token source for a repository, holding read access to its pull requests and refs."""
    return GitHubAppAuth(f"github.com/{slug}", permissions=PERMISSIONS)


def _pages(slug: str, path: str, query: Mapping[str, str], auth: Token) -> list[Any]:
    """Return every row of one GitHub listing, following its next links; raise when GitHub refuses a page, when a
    next link leaves the API, which would hand the token to another host, or when the listing is longer than
    `PAGES` pages, so a caller never takes a part of it for the whole."""
    rows: list[Any] = []
    url = f"{API}/repos/{slug}/{path}?{urlencode({**query, 'per_page': PER_PAGE})}"
    for _ in range(PAGES):
        headers = {"Authorization": f"Bearer {auth.get_token()}", **HEADERS}
        response = requests.get(url, headers=headers, timeout=TIMEOUT)
        response.raise_for_status()
        rows.extend(response.json())
        if "next" not in response.links:
            return rows
        url = response.links["next"]["url"]
        if not url.startswith(f"{API}/"):
            raise OSError(f"{path} of {slug} continues outside {API}")
    raise OSError(f"{path} of {slug} holds more than {PAGES} pages")


@step("open heads")
def _heads(slug: str, auth: Token) -> frozenset[str]:
    """Return the open pull request heads and the plant branch heads one reading of the two listings names."""
    pulls = _pages(slug, PULLS, {"state": "open"}, auth)
    plants = _pages(slug, PLANTS, {}, auth)
    return frozenset([*(pull["head"]["sha"] for pull in pulls), *(plant["object"]["sha"] for plant in plants)])


def _settled(slug: str, auth: Token) -> frozenset[str]:
    """Return the first reading of the two listings that the reading after it repeats; raise when `READINGS`
    readings hold no two in a row that agree, so a listing that changes under its reader names no heads."""
    last = _heads(slug, auth)
    for _ in range(READINGS - 1):
        heads = _heads(slug, auth)
        if heads == last:
            return heads
        last = heads
    raise OSError(f"the listings of {slug} changed through {READINGS} readings")


class OpenHeads:
    """The open pull request heads and branch heads of a repository."""

    def __init__(self, auth: Callable[[str], Token], branches: Callable[[str], frozenset[str]]) -> None:
        self.auth = auth
        self.branches = branches

    def __call__(self, repo: str, looked: frozenset[str]) -> frozenset[str]:
        """Return heads the repository still wants graded, every one of the heads looked at that it wants among them.
        The branches alone answer when they hold them all. For a head they do not hold, the listings are read until two
        readings in a row name the same heads, since a pull request closed between two pages moves a later one out of a
        single reading. The branches are then read once more, since a head may have become one meanwhile, and only once,
        since git answers every branch at one time and thousands of them never stand still for another reading.
        Whatever keeps a listing from being read or understood is raised as an OSError."""
        slug = urlsplit(repo).path.removeprefix("/")
        try:
            branches = self.branches(repo)
            if looked <= branches:
                return branches
            return _settled(slug, self.auth(slug)) | self.branches(repo)
        except (KeyError, TypeError, ValueError) as error:
            raise OSError(f"the listings of {slug} cannot be read: {error!r}") from error
        except subprocess.SubprocessError as error:
            raise OSError(f"the branches of {slug} cannot be listed: {failure(error)}") from error


def plain(origin: Mapping[str, Any]) -> bool:
    """Whether a live grade is a pull request grade GitHub delivered, not one pushed to a grade ref."""
    return origin["tier"] == Priority.PULL_REQUEST and not origin["ref"]


def repositories(origins: Origins) -> list[str]:
    """Return, in order, the repositories with a live pull request grade that has no grade ref."""
    return sorted({origin["repo"] for origin in origins.values() if plain(origin)})


def looked_at(origins: Origins, repo: str) -> frozenset[str]:
    """Return the heads of a repository's live pull request grades that have no grade ref."""
    return frozenset(origin["head"] for origin in origins.values() if plain(origin) and origin["repo"] == repo)


def stale(origins: Origins, wanted: Mapping[str, frozenset[str]]) -> dict[str, tuple[str, str]]:
    """Return the repository and head of every live pull request grade with no grade ref whose head its repository's
    listing does not hold; a repository with no listing has no stale grade."""
    return {
        run: (origin["repo"], origin["head"])
        for run, origin in origins.items()
        if plain(origin) and origin["repo"] in wanted and origin["head"] not in wanted[origin["repo"]]
    }


@step("unserved")
def retire_unserved(queue: Queue, reachable: Callable[[str, str], bool], job: Job, repo: str, head: str) -> None:
    """Retire a finished unserved job only when no ref GitHub serves reaches its head, so a head nobody wants is never
    leased again; on a head still wanted, or when the refs cannot be read, the job fails its gate closed and stays
    retryable."""
    if job.outcome != UNSERVED:
        return
    try:
        wanted = reachable(repo, head)
    except (subprocess.SubprocessError, OSError):
        return
    if not wanted:
        queue.retire([job.id])


def twin(origin: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether another live grade is a pull request grade with no grade ref of the same repository and head."""
    return plain(other) and other["repo"] == origin["repo"] and other["head"] == origin["head"]


def closing(bases: Mapping[str, str], base: str) -> tuple[list[str], list[str]]:
    """Return, of the live grades one lane holds of one head by base, the runs a closed pull request of the given
    base ends and the runs that stay, each in run order."""
    gone = sorted(run for run, held in bases.items() if held == base)
    return gone, sorted(bases.keys() - set(gone))


def listed(repo: str, heads: int, origins: Origins, gone: Mapping[str, tuple[str, str]], dropped: int) -> str:
    """Return the line counting one repository in a part of the sweep: the heads listed, its live pull request grades
    looked at, the grades retired and the pending units dropped."""
    live = sum(1 for origin in origins.values() if plain(origin) and origin["repo"] == repo)
    retired = sum(1 for name, _ in gone.values() if name == repo)
    return (
        f"listed {heads} wanted heads of {repo}: {live} live pull request grades, {retired} retired, "
        f"{dropped} pending units dropped"
    )


def branchless(tier: int, lane: str, head: str, ref: str) -> bool:
    """Whether a promotion grade or waiting head was asked by a push that named no branch: it holds its own head as
    its lane and no grade ref."""
    return tier == Priority.PROMOTION and lane == head and not ref


def unbranched(waiting: int, live: int, dropped: int) -> str:
    """Return the line counting the promotion work of pushes that named no branch that a part of the sweep retired: the
    waiting heads dropped, the live grades retired and the pending units dropped."""
    return (
        f"retired the promotion grades of pushes that named no branch: {waiting} waiting heads dropped, "
        f"{live} live grades retired, {dropped} pending units dropped"
    )
