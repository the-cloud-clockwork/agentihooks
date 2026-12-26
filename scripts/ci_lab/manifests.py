"""The packed dependency manifest of a dev commit, read from its dev push Tests run through the GitHub API.

`fetch` finds the dev runs of the Tests workflow that graded one commit, lists each run's `dep-manifest-packed` artifact
and downloads its archive. A commit with no such run or artifact, an expired artifact, an archive GitHub answers is
gone and a manifest recorded for another commit answer None; a refused or unanswered request or an archive without a
readable `packed.json` raises `FetchRefused`, and a request GitHub never answered or answered with a server error raises
its subclass `FetchUnanswered`. `Actions` reads one repository's Actions API with a token the lab's
GitHub App scopes to actions read, and `Fetcher` keeps one reader per repository the lab grades. `Background` runs
those fetches off the scheduler pass and answers only finished ones, raising `FetchPending` while one still runs.
"""

import io
import json
import time
import zipfile
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from typing import Any, Protocol

import requests

from scripts.ci_gate_dispatch import graded_head
from scripts.ci_lab.checks import Token
from scripts.github_app import GitAuthRefused, GitHubAppAuth

__all__ = [
    "ARTIFACT",
    "PERMISSIONS",
    "Actions",
    "Background",
    "FetchPending",
    "FetchRefused",
    "FetchUnanswered",
    "Fetcher",
    "GitHub",
    "Packed",
    "Search",
    "fetch",
    "load",
    "nearest",
    "parsed",
]

API = "https://api.github.com"
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
PERMISSIONS = {"actions": "read"}
TIMEOUT = 30
OK = 200
GONE = 410
SERVER_ERROR = 500
DEV_RUNS_PATH = "actions/workflows/test.yml/runs?branch=dev&"
DEV_PUSH_RUNS_PATH = f"{DEV_RUNS_PATH}head_sha="
GATE_RUNS_PATH = f"{DEV_RUNS_PATH}event=workflow_dispatch&per_page=100"
ARTIFACT = "dep-manifest-packed"
ARTIFACTS_BY_NAME_QUERY = f"artifacts?name={ARTIFACT}"
PACKED = "packed.json"
KEPT_PATH = f"actions/{ARTIFACTS_BY_NAME_QUERY}&per_page=100"
WORKERS = 4
SEARCH_WAIT_S = 180.0
FRESH_S = 300.0
ABSENT_S = 3600.0


class FetchRefused(ValueError):
    """GitHub refused or never answered a manifest request, or sent an archive without a readable packed manifest."""


class FetchUnanswered(FetchRefused):
    """GitHub never answered a manifest request or answered it with a server error, so a later request may succeed."""


class FetchPending(FetchUnanswered):
    """A manifest fetch still runs off the scheduler pass, so a later call answers it."""


class GitHub(Protocol):
    """One repository's GitHub Actions API."""

    def json(self, path: str) -> dict[str, Any]:
        """Return the JSON GitHub answers to a GET of a path and query under the repository."""
        ...

    def archive(self, path: str) -> bytes | None:
        """Return the bytes a GET under the repository downloads, None when GitHub answers they are gone."""
        ...


def _accepted(response: requests.Response, path: str) -> requests.Response:
    """Return an answer GitHub accepted, or raise FetchRefused naming the request and its status, FetchUnanswered for a
    server error."""
    if response.status_code != OK:
        refused = FetchUnanswered if response.status_code >= SERVER_ERROR else FetchRefused
        raise refused(f"GET {path} answered {response.status_code}")
    return response


class Actions:
    """One repository's Actions API, read with a token the lab's GitHub App scopes to actions read."""

    def __init__(self, repo: str, auth: Token | None = None) -> None:
        self.repo = repo
        self.auth: Token = auth if auth is not None else GitHubAppAuth(f"github.com/{repo}", permissions=PERMISSIONS)

    def json(self, path: str) -> dict[str, Any]:
        """Return the JSON of an accepted answer, or raise FetchRefused."""
        data: dict[str, Any] = _accepted(self._get(path), path).json()
        return data

    def archive(self, path: str) -> bytes | None:
        """Return the downloaded bytes, None when GitHub answers they are gone, or raise FetchRefused."""
        response = self._get(path)
        return None if response.status_code == GONE else _accepted(response, path).content

    def _get(self, path: str) -> requests.Response:
        """Send one GET under the repository with a fresh token; requests drops it on the archive's storage redirect.
        A request that fails before GitHub answers it, a token mint without an answer included, raises FetchUnanswered
        naming it."""
        try:
            return requests.get(
                f"{API}/repos/{self.repo}/{path}",
                headers={"Authorization": f"Bearer {self.auth.get_token()}", **HEADERS},
                timeout=TIMEOUT,
            )
        except requests.RequestException as error:
            raise FetchUnanswered(f"GET {path} failed: {error}") from error
        except GitAuthRefused as error:
            refused = (
                FetchUnanswered if error.status_code is not None and error.status_code >= SERVER_ERROR else FetchRefused
            )
            raise refused(f"GET {path} token mint failed: {error}") from error


class Packed(bytes):
    """A packed manifest file with the parse that read its commit, held until `parsed` hands it over."""

    parse: dict[str, Any] | None = None


class Integers(dict[str, int]):
    """The integers one JSON document names, each made once, since json makes a new object per mention."""

    def __missing__(self, text: str) -> int:
        self[text] = found = int(text)
        return found


def load(data: str | bytes) -> dict[str, Any]:
    """Return a packed manifest file parsed, every mention of a number sharing one object."""
    found: dict[str, Any] = json.loads(data, parse_int=Integers().__getitem__)
    return found


def parsed(packed: bytes) -> dict[str, Any]:
    """Return a packed manifest file parsed: the parse its fetch made, handed over once since unpacking consumes it,
    or a new one."""
    if isinstance(packed, Packed):
        held, packed.parse = packed.parse, None
        if held is not None:
            return held
    return load(packed)


def _read_packed(data: bytes, path: str) -> tuple[bytes, Any]:
    """Return the packed manifest file of an artifact archive, holding its parse, and the commit it records, or raise
    FetchRefused naming the archive."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            packed = Packed(archive.read(PACKED))
        found = load(packed)
        packed.parse = found
        return packed, found["commit"]
    except (zipfile.BadZipFile, KeyError, TypeError, ValueError) as error:
        raise FetchRefused(f"{path} holds no readable {PACKED}") from error


def _runs(github: GitHub, commit: str) -> Iterator[int]:
    """Yield the ids of the dev Tests runs of a commit: those that started on it, then the gate runs that started on
    another tip and name it in their title.

    A fork's pull request from a branch named dev is listed under the same branch, so its runs are left out.
    """
    for run in github.json(f"{DEV_PUSH_RUNS_PATH}{commit}")["workflow_runs"]:
        if run["event"] in ("push", "workflow_dispatch"):
            yield run["id"]
    for run in github.json(GATE_RUNS_PATH)["workflow_runs"]:
        if run["head_sha"] != commit and graded_head(run) == commit:
            yield run["id"]


def fetch(github: GitHub, commit: str) -> bytes | None:
    """Return the packed manifest file the dev Tests run of a commit kept, None when no run kept a live one."""
    for run in _runs(github, commit):
        for artifact in github.json(f"actions/runs/{run}/{ARTIFACTS_BY_NAME_QUERY}")["artifacts"]:
            path = f"actions/artifacts/{artifact['id']}/zip"
            data = None if artifact["expired"] else github.archive(path)
            if data is None:
                continue
            packed, recorded = _read_packed(data, path)
            if recorded == commit:
                return packed
    return None


def _kept(github: GitHub) -> dict[str, list[str]]:
    """Return the path of each live packed manifest archive among the newest GitHub lists, by the dev commit its run
    graded: the one a gate run names in its title, else the one the run started on."""
    titled = {run["id"]: graded_head(run) for run in github.json(GATE_RUNS_PATH)["workflow_runs"]}
    found: dict[str, list[str]] = {}
    for artifact in github.json(KEPT_PATH)["artifacts"]:
        run = artifact["workflow_run"]
        own = run["head_branch"] == "dev" and run["head_repository_id"] == run["repository_id"]
        if own and not artifact["expired"]:
            commit = titled.get(run["id"]) or run["head_sha"]
            found.setdefault(commit, []).append(f"actions/artifacts/{artifact['id']}/zip")
    return found


def nearest(github: GitHub, commits: Sequence[str]) -> tuple[str, bytes] | None:
    """Return the first of the commits whose packed manifest GitHub keeps, with its file, None when it keeps none. Two
    listings answer for every commit, so the search costs the same however far back that commit lies."""
    kept = _kept(github)
    for commit in commits:
        for path in kept.get(commit, ()):
            data = github.archive(path)
            if data is None:
                continue
            packed, recorded = _read_packed(data, path)
            if recorded == commit:
                return commit, packed
    return None


class Fetcher:
    """The manifest fetch of every repository the lab grades, through one reader per repository."""

    def __init__(self, reader: Callable[[str], GitHub] = Actions) -> None:
        self.reader = reader
        self.readers: dict[str, GitHub] = {}

    def __call__(self, slug: str, commit: str) -> bytes | None:
        """Return the packed manifest of a dev commit of the owner/name repository, or None."""
        return fetch(self._reader(slug), commit)

    def nearest(self, slug: str, commits: Sequence[str]) -> tuple[str, bytes] | None:
        """Return the first of the commits whose packed manifest the owner/name repository keeps, with it, or None."""
        return nearest(self._reader(slug), commits)

    def _reader(self, slug: str) -> GitHub:
        """Return the repository's one reader, made on its first use."""
        if slug not in self.readers:
            self.readers[slug] = self.reader(slug)
        return self.readers[slug]


class Search:
    """Searches for the nearest kept manifest, each waited for at most `SEARCH_WAIT_S`, so a GitHub that never answers
    cannot hold the caller; the search then raises FetchPending."""

    def __init__(self, nearest: Callable[[str, Sequence[str]], tuple[str, bytes] | None]) -> None:
        self.nearest = nearest
        self.pool = ThreadPoolExecutor(WORKERS)

    def __call__(self, slug: str, commits: Sequence[str]) -> tuple[str, bytes] | None:
        """Return the first of the commits that has a manifest, with it, None when none has, or raise its error."""
        limit = SEARCH_WAIT_S
        try:
            return self.pool.submit(self.nearest, slug, commits).result(limit)
        except TimeoutError as error:
            raise FetchPending(f"{slug} manifest search still runs after {limit:g} s") from error


class Background:
    """Manifest fetches run off the scheduler pass on at most `workers` threads at once. A call starts the fetch of a
    repository's commit and raises FetchPending until it finished; a failed fetch then raises its error once. A fetch
    that found a manifest answers every call until `fresh_s` after it started, so no manifest stays in memory longer.
    One that found none answers until `absent_s` after it started: a search passes one commit per scheduler pass, and
    its first answers must last until it has passed the last commit of its depth."""

    def __init__(
        self,
        fetch: Callable[[str, str], bytes | None],
        workers: int = WORKERS,
        fresh_s: float = FRESH_S,
        clock: Callable[[], float] = time.monotonic,
        absent_s: float = ABSENT_S,
    ) -> None:
        self.fetch = fetch
        self.fresh_s = fresh_s
        self.absent_s = absent_s
        self.clock = clock
        self.pool = ThreadPoolExecutor(workers)
        self.lock = Lock()
        self.fetches: dict[tuple[str, str], tuple[float, Future[bytes | None]]] = {}

    def __call__(self, slug: str, commit: str) -> bytes | None:
        """Return the finished fetch of a dev commit of the owner/name repository, or raise FetchPending while it runs
        and its error once it failed."""
        with self.lock:
            now = self.clock()
            self.fetches = {
                key: (started, future)
                for key, (started, future) in self.fetches.items()
                if not future.done() or now - started < self._kept_s(future)
            }
            key = (slug, commit)
            if key not in self.fetches:
                self.fetches[key] = (now, self.pool.submit(self.fetch, slug, commit))
            future = self.fetches[key][1]
            if not future.done():
                raise FetchPending(f"{slug} manifest of {commit} is still fetching")
            if future.exception() is not None:
                del self.fetches[key]
        return future.result()

    def _kept_s(self, future: Future[bytes | None]) -> float:
        """Return how long after its start a finished fetch keeps answering: the absent window when it found no
        manifest, the fresh window when it found one or failed."""
        absent = future.exception() is None and future.result() is None
        return self.absent_s if absent else self.fresh_s
