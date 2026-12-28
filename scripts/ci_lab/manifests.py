"""The nearest packed dependency manifest dev keeps, read from its Tests runs through the GitHub API.

`nearest` lists the live `dep-manifest-packed` artifacts of dev once and downloads the archive of the first of the
given commits that kept one. An expired artifact, an archive GitHub answers is gone and a manifest recorded for another
commit are passed over; a refused or unanswered request or an archive without a readable `packed.json` raises
`FetchRefused`, and a request GitHub never answered or answered with a server error raises its subclass
`FetchUnanswered`, `FetchLimited` when GitHub refused it for a rate limit. `Actions` reads one repository's Actions API with a token the lab's GitHub App scopes to actions
read, and `Fetcher` keeps one reader per repository the lab grades. `Background` runs those searches off the scheduler
pass and answers only finished ones, raising `FetchPending` while one still runs.
"""

import io
import json
import time
import zipfile
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from typing import Any, Protocol

import requests

from scripts.ci_gate_dispatch import graded_head
from scripts.ci_lab.checks import Token
from scripts.github_app import GitAuthRefused, GitHubAppAuth, limited_until

__all__ = [
    "ARTIFACT",
    "PERMISSIONS",
    "Actions",
    "Background",
    "FetchLimited",
    "FetchPending",
    "FetchRefused",
    "FetchUnanswered",
    "Fetcher",
    "GitHub",
    "Nearest",
    "Packed",
    "Search",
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
GATE_RUNS_PATH = "actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&per_page=100"
ARTIFACT = "dep-manifest-packed"
PACKED = "packed.json"
KEPT_PATH = f"actions/artifacts?name={ARTIFACT}&per_page=100"
WORKERS = 4
SEARCH_WAIT_S = 180.0
FRESH_S = 300.0
ABSENT_S = 3600.0
JOIN_S = 300.0

Nearest = Callable[[str, Sequence[str]], tuple[str, bytes] | None]


class FetchRefused(ValueError):
    """GitHub refused or never answered a manifest request, or sent an archive without a readable packed manifest."""


class FetchUnanswered(FetchRefused):
    """GitHub never answered a manifest request or answered it with a server error, so a later request may succeed."""


class FetchLimited(FetchUnanswered):
    """GitHub refused a request for a rate limit and is asked nothing more before the epoch second `until`."""

    def __init__(self, message: str, until: float) -> None:
        super().__init__(message)
        self.until = until

    def hold(self) -> None:
        """Raise the refusal again while its limit lasts."""
        if time.time() < self.until:
            raise FetchLimited(str(self), self.until)


class FetchPending(FetchUnanswered):
    """A manifest fetch still runs off the scheduler pass, so a later call answers it. `search` is that fetch, when one
    can be waited for."""

    search: Future[tuple[str, bytes] | None] | None = None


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
    server error and FetchLimited for a rate limit."""
    if response.status_code != OK:
        raise _refusal(f"GET {path} answered {response.status_code}", response.status_code, limited_until(response))
    return response


def _refusal(said: str, status: int | None, until: float | None) -> FetchRefused:
    """Return the error of a request GitHub refused with a status, limited until an epoch second or not."""
    if until is not None:
        return FetchLimited(said, until)
    return FetchUnanswered(said) if status is not None and status >= SERVER_ERROR else FetchRefused(said)


class Actions:
    """One repository's Actions API, read with a token the lab's GitHub App scopes to actions read. Once GitHub refused
    a request for a rate limit, every request raises that refusal unsent until the limit is over."""

    def __init__(self, repo: str, auth: Token | None = None) -> None:
        self.repo = repo
        self.auth: Token = auth if auth is not None else GitHubAppAuth(f"github.com/{repo}", permissions=PERMISSIONS)
        self.limited: FetchLimited | None = None

    def json(self, path: str) -> dict[str, Any]:
        """Return the JSON of an accepted answer, or raise FetchRefused."""
        data: dict[str, Any] = self._sent(path).json()
        return data

    def archive(self, path: str) -> bytes | None:
        """Return the downloaded bytes, None when GitHub answers they are gone, or raise FetchRefused."""
        response = self._sent(path, GONE)
        return None if response.status_code == GONE else response.content

    def _sent(self, path: str, *also: int) -> requests.Response:
        """Return the answer to one GET when GitHub accepted it or its status is one of `also`."""
        if self.limited is not None:
            self.limited.hold()
        try:
            response = self._get(path)
            return response if response.status_code in also else _accepted(response, path)
        except FetchLimited as error:
            self.limited = error
            raise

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
            said = f"GET {path} token mint failed: {error}"
            raise _refusal(said, error.status_code, error.limited_until) from error


class Packed(bytes):
    """A packed manifest file with the parse that read its commit, held until `parsed` hands it over."""

    parse: dict[str, Any] | None = None


class Integers(dict[str, int]):
    """The integers one JSON document names, each made once, since json makes a new object per mention."""

    def __missing__(self, text: str) -> int:
        self[text] = found = int(text)
        return found


def load(data: str | bytes) -> dict[str, Any]:
    """Return a packed manifest file parsed, every mention of a number sharing one object, without the lines each test
    ran, which no expansion reads."""
    found: dict[str, Any] = json.loads(data, parse_int=Integers().__getitem__)
    if "lines" in found:
        found.update(lines={}, spans=[])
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
    """The manifest search of every repository the lab grades, through one reader per repository."""

    def __init__(self, reader: Callable[[str], GitHub] = Actions) -> None:
        self.reader = reader
        self.readers: dict[str, GitHub] = {}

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

    def __init__(self, nearest: Nearest) -> None:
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
    """Manifest searches run off the scheduler pass on at most `workers` threads at once, one per first commit of a
    repository. A call starts the search and raises FetchPending until it finished; a failed search then raises its
    error once. A search that found a manifest answers every call until `fresh_s` after it started, with an empty file
    once `let_go` was told the file is stored. One that found none answers until `absent_s` after it started."""

    def __init__(
        self,
        fetch: Nearest,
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
        self.fetches: dict[tuple[str, str], tuple[float, Future[tuple[str, bytes] | None]]] = {}

    def __call__(self, slug: str, commits: Sequence[str]) -> tuple[str, bytes] | None:
        """Return the finished search of the commits of the owner/name repository, or raise FetchPending while it runs
        and its error once it failed. The answer is the one of the first call that named their first commit, or of the
        search of a later one that `_searched` names, so commits that come faster than a search share one."""
        with self.lock:
            now = self.clock()
            self.fetches = {
                key: (started, future)
                for key, (started, future) in self.fetches.items()
                if not future.done() or now - started < self._kept_s(future)
            }
            key = (slug, self._searched(slug, commits, now))
            if key not in self.fetches:
                self.fetches[key] = (now, self.pool.submit(self.fetch, slug, commits))
            future = self.fetches[key][1]
            if not future.done():
                pending = FetchPending(f"{slug} manifest of {key[1]} is still fetching")
                pending.search = future
                raise pending
            if future.exception() is not None:
                del self.fetches[key]
        return future.result()

    def let_go(self, slug: str, commit: str) -> None:
        """Drop the file of every finished search of the repository that found the commit's manifest, now stored; the
        search still answers the commit."""
        with self.lock:
            for key, (started, future) in self.fetches.items():
                if key[0] != slug or not future.done() or future.exception() is not None:
                    continue
                found = future.result()
                if found is not None and found[0] == commit:
                    light: Future[tuple[str, bytes] | None] = Future()
                    light.set_result((commit, b""))
                    self.fetches[key] = (started, light)

    def _searched(self, slug: str, commits: Sequence[str], now: float) -> str:
        """Return the first of the commits whose own search answers: the first commit's while it is kept, else one that
        started less than `JOIN_S` ago, so a search that never ends holds no newer commit for longer; the first
        commit when none does."""
        for commit in commits:
            started, _ = self.fetches.get((slug, commit), (None, None))
            if started is not None and (commit == commits[0] or now - started < JOIN_S):
                return commit
        return commits[0]

    def _kept_s(self, future: Future[tuple[str, bytes] | None]) -> float:
        """Return how long after its start a finished fetch keeps answering: the absent window when it found no
        manifest, the fresh window when it found one or failed."""
        absent = future.exception() is None and future.result() is None
        return self.absent_s if absent else self.fresh_s
