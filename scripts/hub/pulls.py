import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, cast

from scripts.events.bus import Bus, StateConflict, StateStore
from scripts.events.envelope import Envelope
from scripts.events.nats_legacy import EVENTS_MAX_AGE_S
from scripts.events.subjects import subject
from scripts.hub import lease
from scripts.hub.registry import Reactor
from scripts.swarm import merge_queue, run_wait
from scripts.swarm.store import SwarmError

BUCKET = "hub-github"
OPEN = "open"
KNOWN = "known-swarms"
SUITE = "suite"
POLLED = "polled"
SWEEP = "sweep"
HEALTH = "health"
SLICE_MS = 10_000
INTERVAL_MS = 300_000
FLUSH_AFTER_MS = 60_000
FETCH_ERRORS = (SwarmError, KeyError, TypeError)
ATTEMPTS = 8
AUTHOR = "github"
ENTITY = "pull"
URL = re.compile(r"https://github\.com/[^/\s]+/[^/\s]+/pull/[0-9]+")
STATES = {"OPEN": "open", "CLOSED": "closed", "MERGED": "merged"}
TERMINAL = frozenset({"closed", "merged"})
ARRIVED = {"merged": "pull.merged", "closed": "pull.closed"}
QUERY = """query($url: URI!) { resource(url: $url) { ... on PullRequest {
    state headRefOid mergeQueueEntry { id }
    commits(last: 1) { nodes { commit { checkSuites(first: 100) {
        nodes { databaseId status conclusion app { slug } }
    } } } }
} } }"""


@dataclass(frozen=True)
class Observation:
    url: str
    state: str | None = None
    head: str | None = None
    queued: bool | None = None
    checks_head: str | None = None
    suites: dict = field(default_factory=dict)
    culprit: dict[str, object] | None = None


def key(url: str) -> str:
    return "pull." + hashlib.sha256(url.lower().encode()).hexdigest()


def repository_key(repository: str) -> str:
    """Return the state key of the swarms with an open or unreleased tracked pull request in ``repository``."""
    return "repo." + hashlib.sha256(repository.lower().encode()).hexdigest()


def _record(value: Any) -> dict[str, list[str]]:
    """Return the repository record ``value`` as its swarms and the swarms awaiting a release, reading a legacy list of
    swarms as both."""
    if isinstance(value, list):
        return {"swarms": value, "unreleased": value}
    return {"swarms": [], "unreleased": [], **(value or {})}


def _joined(swarm: str, value: Any) -> dict[str, list[str]] | None:
    """Return the repository record ``value`` with ``swarm`` listed in order, or None when it already is."""
    record = _record(value)
    if swarm in record["swarms"]:
        return None
    return {**record, "swarms": sorted([*record["swarms"], swarm])}


def _merged(swarms: list[str], value: Any) -> dict[str, list[str]] | None:
    """Return the repository record ``value`` with ``swarms`` listed and awaiting a release, or None when they already
    are."""
    record = _record(value)
    merged = {"swarms": sorted({*record["swarms"], *swarms}), "unreleased": sorted({*record["unreleased"], *swarms})}
    return None if merged == record else merged


def _closed(swarms: list[str], busy: set[str], value: Any) -> dict[str, list[str]] | None:
    """Return the repository record ``value`` without each of ``swarms`` that has no open pull request in ``busy`` and
    no merge awaiting a release, or None when every one stays."""
    record = _record(value)
    kept = [
        swarm for swarm in record["swarms"] if swarm not in swarms or swarm in busy or swarm in record["unreleased"]
    ]
    return None if kept == record["swarms"] else {**record, "swarms": kept}


def _released(busy: set[str], value: Any) -> dict[str, list[str]] | None:
    """Return the repository record ``value`` once a release reached its swarms, keeping only those with an open pull
    request in ``busy``, or None when that changes nothing."""
    record = _record(value)
    released = {"swarms": [swarm for swarm in record["swarms"] if swarm in busy], "unreleased": []}
    return None if released == record else released


def suite_result(app: dict | None, conclusion: str) -> dict:
    return {"app": (app or {"slug": ""})["slug"], "conclusion": conclusion.lower()}


def fetch(url: str, run: Callable | None = None) -> Observation:
    pull = merge_queue.graphql(QUERY, {"url": url}, run or subprocess.run)["resource"]
    if pull is None:
        raise SwarmError(f"GitHub has no pull request at {url}")
    commits = pull["commits"]["nodes"]
    suites = commits[0]["commit"]["checkSuites"]["nodes"] if commits else []
    completed = {
        str(suite["databaseId"]): suite_result(suite["app"], suite["conclusion"])
        for suite in suites
        if suite["status"] == "COMPLETED"
    }
    head = pull["headRefOid"]
    return Observation(url, STATES[pull["state"]], head, pull["mergeQueueEntry"] is not None, head, completed)


def _update(state: StateStore, name: str, change: Callable[[object], object]) -> object:
    for _ in range(ATTEMPTS):
        entry = state.get(name)
        value = change(None if entry is None else json.loads(entry.value))
        if value is None:
            return None
        encoded = json.dumps(value).encode()
        try:
            if entry is None:
                state.create(name, encoded)
            else:
                state.update(name, encoded, entry.revision)
            return value
        except StateConflict:
            continue
    raise StateConflict("hub github state remained contended")


def _changes(snapshot: dict, seen: Observation) -> list[tuple[str, dict]]:
    found = []
    if seen.head is not None and seen.head != snapshot["head"]:
        if snapshot["head"] is not None:
            found.append(("pull.pushed", {"previous": snapshot["head"]}))
        early = snapshot["early"].get(seen.head, {})
        snapshot["head"], snapshot["suites"], snapshot["early"] = seen.head, {}, {}
        found += _suites(snapshot, early)
    if seen.state is not None and seen.state != snapshot["state"]:
        if snapshot["state"] is None and seen.state in TERMINAL:
            found.append(("pull.opened", {}))
        found.append((ARRIVED.get(seen.state) or ("pull.reopened" if snapshot["state"] else "pull.opened"), {}))
        snapshot["state"] = seen.state
    if snapshot["state"] in TERMINAL:
        snapshot["queued"] = False
    elif seen.queued is not None and seen.queued != snapshot["queued"]:
        named = {} if seen.culprit is None else {"culprit": seen.culprit}
        found.append(("merge.queued" if seen.queued else "merge.dequeued", named))
        snapshot["queued"] = seen.queued
    if seen.checks_head is not None and seen.checks_head == snapshot["head"]:
        found += _suites(snapshot, seen.suites)
    elif seen.checks_head is not None:
        snapshot["early"][seen.checks_head] = {**snapshot["early"].get(seen.checks_head, {}), **seen.suites}
    return found


def _suites(snapshot: dict, suites: dict) -> list[tuple[str, dict]]:
    found = []
    for suite, result in sorted(suites.items()):
        if snapshot["suites"].get(suite) != result:
            found.append(("checks.completed", {"suite": suite, **result}))
            snapshot["suites"][suite] = result
    return found


def _rows(snapshot: dict, found: list[tuple[str, dict]], now: int) -> list[dict]:
    rows = []
    url = snapshot["url"]
    for kind, extra in found:
        snapshot["version"] += 1
        data = {"url": url, "state": snapshot["state"], "head": snapshot["head"], "queued": snapshot["queued"], **extra}
        for swarm in snapshot["swarms"]:
            digest = hashlib.sha256(json.dumps([swarm, url, snapshot["version"]]).encode()).hexdigest()
            event = Envelope(digest, kind, swarm, ENTITY, url, snapshot["version"], now, AUTHOR, data)
            rows.append({"subject": subject(swarm, *kind.split(".")), "event": event.to_dict()})
    return rows


def _resumed(urls: list[str], cursor: str | None) -> list[str]:
    """Return the open URLs from ``cursor`` on, or every one when the cursor has left the index."""
    return urls[urls.index(cursor) :] if cursor in urls else urls


class Pulls:
    def __init__(
        self,
        bus: Bus,
        fetch: Callable[[str], Observation] = fetch,
        clock: lease.Clock = lease.wall_ms,
        index: Bus | None = None,
    ) -> None:
        self._events = bus.events
        self._state = (bus if index is None else index).state(BUCKET)
        self._fetch = fetch
        self._clock = clock
        self._late = 0
        self._known: set[str] = set()

    def reactor(self) -> Reactor:
        return Reactor("pulls", "swarm.*.task.*", self.handle, singleton=True, poll=self.poll)

    def handle(self, event: Envelope) -> None:
        self.know(event.swarm)
        url = event.data.get("pr_url")
        if event.type == "task.changed" and isinstance(url, str) and URL.fullmatch(url):
            self.track(event.swarm, url)
        self._late = max(self._late, self._clock() - event.time)

    def track(self, swarm: str, url: str) -> None:
        def add(snapshot):
            snapshot = snapshot or {
                "url": url,
                "swarms": [],
                "state": None,
                "head": None,
                "queued": False,
                "suites": {},
                "early": {},
                "version": 0,
                "pending": [],
            }
            if swarm in snapshot["swarms"]:
                return None
            return {**snapshot, "swarms": sorted([*snapshot["swarms"], swarm])}

        added = _update(self._state, key(url), add)
        stored = self._snapshot(url) or {}
        name = repository_key(url.rsplit("/pull/", 1)[0])
        if stored["state"] not in TERMINAL:
            self._index(stored["url"], True)
            _update(self._state, name, partial(_joined, swarm))
        elif added is not None and stored["state"] == "merged":
            _update(self._state, name, partial(_merged, [swarm]))

    def observe(self, seen: Observation) -> None:
        now = self._clock()
        created = []
        moved: list[str] = []
        swarms: list[str] = []

        def change(snapshot: Any) -> Any:
            if snapshot is None:
                return None
            after = json.loads(json.dumps(snapshot))
            found = cast(list[tuple[str, Any]], _changes(after, seen))
            moved[:] = [kind for kind, _ in found]
            swarms[:] = after["swarms"]
            created[:] = _rows(after, found, now)
            after["pending"] += created
            return None if after == snapshot else after

        written = _update(self._state, key(seen.url), change) or self._snapshot(seen.url)
        self._publish(seen.url, created)
        if written is not None:
            self._index(written["url"], written["state"] not in TERMINAL)
        self._follow(seen.url.rsplit("/pull/", 1)[0], swarms, moved)

    def announce(self, repository: str, kind: str, ident: str, data: dict[str, object]) -> None:
        """Publish event ``kind`` about change ``ident`` of ``repository`` to every swarm on its record, under one id
        per swarm and change so a redelivery is the same event; a release then drops each swarm with nothing open
        there and leaves none awaiting a release."""
        entry = self._state.get(repository_key(repository))
        now = self._clock()
        swarms = _record(json.loads(entry.value) if entry else None)["swarms"]
        for swarm in swarms:
            digest = hashlib.sha256(json.dumps([swarm, kind, repository.lower(), ident]).encode()).hexdigest()
            entity = kind.split(".")[0]
            event = Envelope(digest, kind, swarm, entity, ident, 1, now, AUTHOR, {"repository": repository, **data})
            self._events.publish(subject(swarm, *kind.split(".")), event)
        if kind == "release.published":
            self._settle(repository, _released)

    def know(self, swarm: str) -> None:
        """Add ``swarm`` to the stored list of swarms a completed check suite is published to."""
        if swarm in self._known:
            return

        def add(value: Any) -> list[str] | None:
            names: list[str] = value or []
            return None if swarm in names else sorted([*names, swarm])

        _update(self._state, KNOWN, add)
        self._known.add(swarm)

    def finished(self, repository: str, suite: str, at: int, data: dict[str, object]) -> None:
        """Publish the check suite ``suite`` of ``repository``, completed at ``at``, to every known swarm. A redelivery
        carries the same id and a rerun of the suite a later time, so a new id and a higher version."""
        entry = self._state.get(KNOWN)
        swarms: list[str] = json.loads(entry.value) if entry else []
        named = {"repository": repository, "suite": suite, **data}
        for swarm in swarms:
            digest = hashlib.sha256(json.dumps([swarm, SUITE, repository.lower(), suite, at]).encode()).hexdigest()
            event = Envelope(digest, "checks.completed", swarm, SUITE, suite, at, self._clock(), AUTHOR, named)
            self._events.publish(subject(swarm, "checks", "completed"), event)

    def _follow(self, repository: str, swarms: list[str], kinds: list[str]) -> None:
        """Keep the record of ``repository`` in step with a pull request of ``swarms`` that moved through ``kinds``: a
        merge leaves its swarms awaiting a release, a close drops those with nothing else open or unreleased there,
        and a reopen lists them again."""
        name = repository_key(repository)
        if "pull.merged" in kinds:
            _update(self._state, name, partial(_merged, swarms))
        elif "pull.closed" in kinds:
            self._settle(repository, partial(_closed, swarms))
        elif "pull.reopened" in kinds:
            for swarm in swarms:
                _update(self._state, name, partial(_joined, swarm))

    def _settle(self, repository: str, change: Callable[[set[str], Any], dict[str, list[str]] | None]) -> None:
        """Rewrite the record of ``repository`` through ``change`` given the swarms with an open tracked pull request
        there, then list again each swarm a pull request opened for while it was rewritten."""
        name = repository_key(repository)
        busy = self._busy(repository)
        _update(self._state, name, partial(change, busy))
        for swarm in self._busy(repository) - busy:
            _update(self._state, name, partial(_joined, swarm))

    def _busy(self, repository: str) -> set[str]:
        """Return the swarms tracking an open pull request in ``repository``, read one by one: the GitHub webhook's login
        may create no consumer, which get_many needs on NATS."""
        index = self._state.get(OPEN)
        prefix = repository.lower() + "/pull/"
        urls: list[str] = json.loads(index.value) if index else []
        entries = [self._state.get(key(url)) for url in urls if url.lower().startswith(prefix)]
        return {swarm for entry in entries if entry is not None for swarm in json.loads(entry.value)["swarms"]}

    def _snapshot(self, url: str) -> dict | None:
        entry = self._state.get(key(url))
        return None if entry is None else json.loads(entry.value)

    def _publish(self, url: str, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        now = self._clock()
        for row in rows:
            if EVENTS_MAX_AGE_S is not None and now - row["event"]["time"] > EVENTS_MAX_AGE_S * 1000:
                continue
            self._events.publish(row["subject"], Envelope.from_dict(row["event"]))
        sent = {row["event"]["id"] for row in rows}
        _update(
            self._state,
            key(url),
            lambda snapshot: {
                **snapshot,
                "pending": [row for row in snapshot["pending"] if row["event"]["id"] not in sent],
            },
        )

    def _index(self, url: str, present: bool) -> None:
        def change(urls):
            urls = urls or []
            if (url in urls) == present:
                return None
            return [*urls, url] if present else [other for other in urls if other != url]

        _update(self._state, OPEN, change)

    def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
        """Sweep the open pull requests for at most ``SLICE_MS``, resuming the sweep a previous call paused.

        A sweep starts once ``INTERVAL_MS`` has passed since the last one started, and records its start in
        ``POLLED`` when it wraps; a rate limit ends it and waits a full interval from this call.
        """
        if not guard():
            return
        now = self._clock()
        sweep = self._sweep(now)
        if sweep is None:
            return
        polled = sweep["started"]
        index = self._state.get(OPEN)
        for url in _resumed(json.loads(index.value) if index else [], sweep.get("next")):
            if not guard():
                return
            if self._clock() >= now + SLICE_MS:
                self._pause(sweep, url)
                return
            pending = self._snapshot(url)["pending"]
            self._publish(url, [row for row in pending if row["event"]["time"] <= now - FLUSH_AFTER_MS])
            try:
                seen = self._fetch(url)
            except FETCH_ERRORS as exc:
                print(f"hub: GitHub poll skipped {url}: {exc}", file=sys.stderr)
                if run_wait.rate_limited(exc):
                    polled = now
                    break
                continue
            self.observe(seen)
        _update(self._state, POLLED, lambda _: polled)
        _update(self._state, SWEEP, lambda _: {})
        self._report({"sweep_ms": self._clock() - sweep["started"]})

    def _sweep(self, now: int) -> dict[str, Any] | None:
        """Return the sweep in progress, a new one starting at ``now`` once the interval has passed, or None."""
        entry = self._state.get(SWEEP)
        sweep: dict[str, Any] = json.loads(entry.value) if entry else {}
        if sweep:
            return sweep
        polled = self._state.get(POLLED)
        if polled is not None and now < json.loads(polled.value) + INTERVAL_MS:
            return None
        return {"started": now}

    def _pause(self, sweep: dict[str, Any], url: str) -> None:
        """Store ``url`` as the next pull request of ``sweep`` and report the track delay so far."""
        _update(self._state, SWEEP, lambda _: {**sweep, "next": url})
        self._report({})

    def _report(self, extra: dict[str, int]) -> None:
        """Write the oldest task event age handled since the last report, with ``extra``, to ``HEALTH``."""
        late, self._late = self._late, 0
        at = self._clock()
        _update(self._state, HEALTH, lambda value: {**(value or {}), "at": at, "track_delay_ms": late, **extra})
