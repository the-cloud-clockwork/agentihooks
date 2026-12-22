"""The test merge GitHub builds for a pull request, read from its API and fetched by sha into the scheduler's
mirror.

`resolve` reads one pull request, takes its `merge_commit_sha` and the git parents of that commit, bound by
`GIT_TIMEOUT` seconds, and returns the merge and its first parent only when the merge's second parent is the head.
GitHub answering with no merge yet raises nothing; a refused request raises `MergeRefused`, an unanswered one or
a fetch of the merge or a read of its parents that fails or runs past its timeout raises the `MergeUnanswered`
subclass; either is one try the caller may spend again. `Background` runs those resolutions off the scheduler
pass on a thread pool, raising its subclass `MergePending` while one still runs under `bound_s` and
`MergeUnanswered` once it has run past it; any other error a resolution thread raised, not already a
`MergeRefused`, it raises wrapped as `MergeUnanswered` instead, so no error of a resolution ever reaches a
caller as anything but the `MergeRefused` family. A finished resolution waits for its own head whatever other
heads are asked meanwhile, `kept_s` after it started at most. A found merge then answers every call of its head
until `fresh_s` after it started, and the first call at or after that once more unless it left unread at
`kept_s`; an absent answer and a failed resolution are each read once and gone, so the next call starts a new
one. `Background.ask` starts a resolution ahead of its first read and reads nothing, and starts one that found
no merge or failed again. `Resolver` keeps one GitHub reader per repository the lab grades, reading the
repository's mirror through the port the scheduler gives it.
"""

import subprocess
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Protocol
from urllib.parse import urlsplit

import requests

from scripts.ci_lab.checks import Token
from scripts.ci_lab.worktrees import Mirror
from scripts.github_app import GitAuthRefused, GitHubAppAuth

__all__ = [
    "BOUND_S",
    "FRESH_S",
    "GIT_TIMEOUT",
    "KEPT_S",
    "PERMISSIONS",
    "WORKERS",
    "Actions",
    "Background",
    "MergePending",
    "MergeRefused",
    "MergeUnanswered",
    "PullRequests",
    "Resolver",
    "no_merges",
    "resolve",
    "unasked",
]

API = "https://api.github.com"
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
PERMISSIONS = {"pull_requests": "read"}
TIMEOUT = 30
OK = 200
SERVER_ERROR = 500
WORKERS = 4
FRESH_S = 30.0
KEPT_S = 3600.0
GIT_TIMEOUT = 30.0
BOUND_S = 45.0


class MergeRefused(ValueError):
    """GitHub refused or never answered a pull request read."""


class MergeUnanswered(MergeRefused):
    """GitHub never answered a pull request read or answered it with a server error, so a later read may succeed."""


class MergePending(MergeUnanswered):
    """A merge resolution still runs off the scheduler pass, so a later call answers it."""


class PullRequests(Protocol):
    """One repository's GitHub pull requests API."""

    def json(self, path: str) -> dict[str, Any]:
        """Return the JSON GitHub answers to a GET of a path under the repository."""
        ...


def _accepted(response: requests.Response, path: str) -> requests.Response:
    """Return an answer GitHub accepted, or raise MergeRefused naming the request and its status, MergeUnanswered for
    a server error."""
    if response.status_code != OK:
        refused = MergeUnanswered if response.status_code >= SERVER_ERROR else MergeRefused
        raise refused(f"GET {path} answered {response.status_code}")
    return response


class Actions:
    """One repository's pull requests API, read with a token the lab's GitHub App scopes to pull requests read."""

    def __init__(self, repo: str, auth: Token | None = None) -> None:
        self.repo = repo
        self.auth: Token = auth if auth is not None else GitHubAppAuth(f"github.com/{repo}", permissions=PERMISSIONS)

    def json(self, path: str) -> dict[str, Any]:
        """Return the JSON of an accepted answer, or raise MergeRefused."""
        data: dict[str, Any] = _accepted(self._get(path), path).json()
        return data

    def _get(self, path: str) -> requests.Response:
        """Send one GET under the repository with a fresh token. A request that fails before GitHub answers it, or a
        token mint without an answer included, raises MergeUnanswered naming it."""
        try:
            return requests.get(
                f"{API}/repos/{self.repo}/{path}",
                headers={"Authorization": f"Bearer {self.auth.get_token()}", **HEADERS},
                timeout=TIMEOUT,
            )
        except requests.RequestException as error:
            raise MergeUnanswered(f"GET {path} failed: {error}") from error
        except GitAuthRefused as error:
            refused = (
                MergeUnanswered if error.status_code is not None and error.status_code >= SERVER_ERROR else MergeRefused
            )
            raise refused(f"GET {path} token mint failed: {error}") from error


def _parents(mirror: Mirror, sha: str, timeout: float | None = None) -> list[str]:
    """Return the git parents of a commit already fetched into the mirror, bound by timeout seconds when given."""
    done = subprocess.run(
        ["git", "-C", str(mirror.store), "rev-list", "--parents", "-n", "1", sha],
        capture_output=True,
        text=True,
        check=True,
        timeout=timeout,
    )
    return done.stdout.split()[1:]


def no_merges(repo: str, number: int, head: str) -> tuple[str, str] | None:
    """The merges port of a scheduler built without one: every pull request grades its bare head, as before this
    port existed."""
    return None


def unasked(repo: str, number: int, head: str) -> None:
    """The ask ahead port of a scheduler built without one: no test merge is asked for before a head's quiet window
    ends."""


def resolve(
    github: PullRequests, mirror: Mirror, number: int, head: str, timeout: float | None = None
) -> tuple[str, str] | None:
    """Return the test merge GitHub built for a pull request and its first parent, fetched into the mirror, or None
    while GitHub has built no such merge yet or the one it names does not have the head as its second parent. A
    fetch of the merge or a read of its parents that fails or runs past timeout seconds raises MergeUnanswered, one
    try the caller may spend again."""
    merge = str(github.json(f"pulls/{number}").get("merge_commit_sha") or "")
    if not merge:
        return None
    try:
        mirror.fetch(merge, timeout=timeout)
        parents = _parents(mirror, merge, timeout=timeout)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise MergeUnanswered(f"fetching the merge of pull request {number} or its parents failed: {error}") from error
    if len(parents) != 2 or parents[1] != head:
        return None
    return merge, parents[0]


class Resolver:
    """The merge resolution of every repository the lab grades, through one GitHub reader and the scheduler's own
    mirror per repository."""

    def __init__(self, mirror: Callable[[str], Mirror], reader: Callable[[str], PullRequests] = Actions) -> None:
        self.mirror = mirror
        self.reader = reader
        self.readers: dict[str, PullRequests] = {}

    def __call__(self, repo: str, number: int, head: str) -> tuple[str, str] | None:
        """Return the resolved merge of a pull request of a repository and its head, or None. The repository is
        named as the scheduler names it, by its address or its owner/name: the reader is built for the owner/name
        and the mirror is asked by the value given."""
        if repo not in self.readers:
            self.readers[repo] = self.reader(urlsplit(repo).path.removeprefix("/"))
        return resolve(self.readers[repo], self.mirror(repo), number, head, timeout=GIT_TIMEOUT)


def _spent(future: Future[tuple[str, str] | None]) -> bool:
    """Whether a resolution finished with nothing its head can grade: it failed, or GitHub had no merge."""
    return future.done() and (future.exception() is not None or future.result() is None)


class Background:
    """Merge resolutions run off the scheduler pass on at most `workers` threads at once. A call starts the
    resolution of a pull request's head and raises MergePending while it waits for a thread or still runs; a
    failed resolution then raises its error once, wrapped as MergeUnanswered when it is not already one of
    MergeRefused's own. A resolution still running `bound_s` after a thread began it raises MergeUnanswered
    instead, counting as one try, and keeps running orphaned; a later call starts it again. One still waiting
    for a thread has read nothing, so it stays pending and spends no try however long it waits. A finished
    resolution waits for the head it was started for: calls for other heads leave it alone until that head
    reads it, and one no head reads is forgotten `kept_s` after a thread began it, so its head asking later
    starts a new one. A resolution that found a merge then answers every call of its head until `fresh_s` after
    a thread began it, and the first call at or after that once more unless it left unread at `kept_s`, so no
    merge is reused longer; an absent answer is read once and then gone, so the next call starts a new resolution
    and so reads GitHub again. `ask` starts a resolution the same way and reads nothing, for a caller that wants
    the answer waiting when it reads later."""

    def __init__(
        self,
        resolve: Callable[[str, int, str], tuple[str, str] | None],
        workers: int = WORKERS,
        fresh_s: float = FRESH_S,
        clock: Callable[[], float] = time.monotonic,
        bound_s: float = BOUND_S,
        kept_s: float = KEPT_S,
    ) -> None:
        self.resolve = resolve
        self.fresh_s = fresh_s
        self.clock = clock
        self.bound_s = bound_s
        self.kept_s = kept_s
        self.pool = ThreadPoolExecutor(workers)
        self.resolutions: dict[tuple[str, int, str], tuple[list[float], Future[tuple[str, str] | None]]] = {}
        self.read: set[tuple[str, int, str]] = set()

    def __call__(self, repo: str, number: int, head: str) -> tuple[str, str] | None:
        """Return the finished resolution of a pull request's head, or raise MergePending while it waits for a
        thread or runs under `bound_s`, MergeUnanswered once it has run past it, and its error once it failed."""
        now = self.clock()
        key = (repo, number, head)
        self.resolutions = {
            each: entry
            for each, entry in self.resolutions.items()
            if self._fresh(now, entry, read=each in self.read) or (each == key and each in self.read)
        }
        self.read.intersection_update(self.resolutions)
        if key not in self.resolutions:
            self._begin(key)
        began, future = self.resolutions[key]
        if not future.done():
            if began and now - began[0] >= self.bound_s:
                del self.resolutions[key]
                raise MergeUnanswered(
                    f"the merge of {repo}#{number} for {head} did not resolve within {self.bound_s:.0f}s"
                )
            raise MergePending(f"the merge of {repo}#{number} for {head} is still resolving")
        error = future.exception()
        if error is not None:
            del self.resolutions[key]
            if isinstance(error, MergeRefused):
                raise error
            raise MergeUnanswered(f"the merge of {repo}#{number} for {head} failed: {error}") from error
        if future.result() is None or now - began[0] >= self.fresh_s:
            del self.resolutions[key]
        else:
            self.read.add(key)
        return future.result()

    def ask(self, repo: str, number: int, head: str) -> None:
        """Start the resolution of a pull request's head ahead of its first read and read nothing: one that waits
        for a thread, still runs or found a merge is left alone, and one that finished with no merge or failed is
        started again, so the head later reads the newest answer and never an absent or failed one asked ahead.
        Only a read prunes the table: an answer asked ahead that no head reads stays until the next read of any
        head finds it `kept_s` old."""
        key = (repo, number, head)
        if key not in self.resolutions or _spent(self.resolutions[key][1]):
            self._begin(key)

    def _begin(self, key: tuple[str, int, str]) -> None:
        """Start the resolution of a pull request's head on the pool, in place of any the table holds for it."""
        began: list[float] = []
        self.resolutions[key] = (began, self.pool.submit(self._run, began, *key))

    def _run(self, began: list[float], repo: str, number: int, head: str) -> tuple[str, str] | None:
        """Resolve on a pool thread, first noting in `began` when the thread took the resolution up: the list
        stays empty while the resolution waits for a thread."""
        began.append(self.clock())
        return self.resolve(repo, number, head)

    def _fresh(self, now: float, entry: tuple[list[float], Future[tuple[str, str] | None]], *, read: bool) -> bool:
        """Return whether a resolution stays, whatever it answered: not yet finished, or finished inside the fresh
        window when its head has read its merge, inside the kept window when no head has read it."""
        began, future = entry
        return not future.done() or now - began[0] < (self.fresh_s if read else self.kept_s)
