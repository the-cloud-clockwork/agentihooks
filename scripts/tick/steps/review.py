"""The review steps of the tick: queue one review lane task per pull request, merge queue group and release a swarm
sees on the events bus, keyed by the change so a repeated event adds nothing."""

import hashlib
import json
import os
import re
import sys
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import cache
from typing import Any, cast
from urllib.parse import unquote

from packaging.version import InvalidVersion, Version

from scripts.events.bus import Bus, Delivery, StateStore
from scripts.events.config import DEFAULT_BACKEND, BusConfig
from scripts.events.factory import open_bus
from scripts.events.subjects import subject
from scripts.hub import pulls
from scripts.review import record
from scripts.swarm.ledger_client import LedgerRefused
from scripts.swarm.ledger_events import SENDER
from scripts.swarm.store import RedisStore
from scripts.swarm_ledger import ledger_comments
from scripts.tick import registry
from scripts.tick.adapters.coordination import StoreCoordination
from scripts.tick.deadline import Deadline
from scripts.tick.ports.contracts import Coordination
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, hook_domains
from scripts.tick.steps.host import held

ACTIVE = ("running", "drained")
BATCH = 50
FETCH_MS = 100
REPLAY_MS = 6 * 3_600_000
BACKLOG_MS = 24 * 3_600_000
KINDS = {
    "pull.opened": "pr",
    "merge_group.requested": "mq",
    "release.published": "rel",
    "pull.merged": "merged",
    "pull.closed": "closed",
}
NOUNS = {"pr": "pull request", "mq": "merge queue group", "rel": "release"}
GROUP_REASON = "A newer merge group for this pull request supersedes this review."


@dataclass(frozen=True)
class ReviewState:
    snapshots: StateStore
    coordination: Coordination
    deadline: Deadline


@dataclass(frozen=True)
class ReviewReads:
    state: ReviewState | None
    group_of: Callable[[str], record.Group | None]
    groups_of: Callable[[Sequence[str]], None]


@cache
def _hub_bus() -> Bus:
    config = replace(BusConfig.from_environ(os.environ), scoped=False)
    return open_bus(config)


@cache
def _bus() -> Bus | None:
    """Return the shared events bus the tick reads, or None on the in process memory backend that sees no hub."""
    config = BusConfig.from_environ(os.environ)
    return None if config.backend == DEFAULT_BACKEND else open_bus(config)


def _durable(slug: str, short: str) -> str:
    """Return the durable consumer name of swarm ``slug`` for review events of kind ``short``."""
    return f"review-{short}-{hashlib.sha256(slug.encode()).hexdigest()[:16]}"


def _change(short: str, data: dict[str, Any]) -> tuple[str, str, str]:
    """Return the identity, forge link and pull request link of the change a review event of kind ``short`` names;
    the pull request link is empty when the change names none."""
    if short == "pr":
        return data["url"], data["url"], data["url"]
    repository = data["repository"]
    if short == "mq":
        number = data.get("number")
        pull = f"{repository}/pull/{number}" if number else ""
        return f"{repository}@{data['head']}", f"{repository}/commit/{data['head']}", pull
    return f"{repository}@{data['tag']}", data["url"], ""


def _label(short: str, data: dict[str, Any], pull: str) -> str:
    """Return the plain words naming the change of a review event of kind ``short``: its pull request number, the
    pull request its merge queue group tests, or its release tag, with the repository name."""
    repository = (pull or data["repository"]).split("/")[4]
    number = pull.split("/")[-1]
    if short == "pr":
        return f"pull request {number} of {repository}"
    if short == "mq":
        tested = f" for pull request {number}" if pull else ""
        return f"the merge queue group{tested} of {repository}"
    return f"release {data['tag']} of {repository}"


def review_task(short: str, data: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    """Return the review lane task for the change a review event of kind ``short`` names, with the phase of the
    author task whose pull request it carries."""
    ident, link, pull = _change(short, data)
    author = next((t for t in doc["tasks"] if pull and str(t.get("pr_url")).lower() == pull.lower()), None)
    noun = NOUNS[short]
    named = f"Review {_label(short, data, pull)}"
    by = f" Author task {author['id']}." if author else " No swarm task carries this change."
    return {
        "task": f"review-{short}-{hashlib.sha256(ident.lower().encode()).hexdigest()[:12]}",
        "title": f"Review this {noun}" if ledger_comments.problems(named, "item") else named,
        "lane": "review",
        "kind": "review",
        "phase": author.get("phase", "") if author else "",
        "description": f"Review the {noun} {link}.{by}",
    }


def _remember(store: RedisStore, slug: str, short: str, data: dict[str, Any]) -> None:
    """Record a merge queue group in the review store so its reviewers can post on the pull requests it tests."""
    if short == "mq":
        record.remember_group(
            store, slug, record.Group(data["repository"], data["head"], data["base"], data["number"] or 0)
        )


def _queue(delivery: Delivery, short: str, slug: str, doc: dict[str, Any], ledger: Any, known: set[str]) -> list[str]:
    """Add the review task of one delivery unless the ledger holds its id, returning the action it took."""
    task = review_task(short, cast(dict[str, Any], delivery.event.data), doc)
    if task["task"] in known:
        return []
    known.add(task["task"])
    try:
        ledger.add_task(slug, task, SENDER)
    except LedgerRefused as exc:
        print(f"review pass: the ledger refused {task['task']}: {exc}", file=sys.stderr)
        return []
    doc["tasks"].append({**task, "id": task["task"], "state": "open"})
    return [f"queued {task['task']} to review a {NOUNS[short]}"]


def _open_reviews(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        task
        for task in doc["tasks"]
        if task.get("lane") == "review"
        and task.get("state") == "open"
        and not task.get("claimed_by")
        and not task.get("out_of_scope")
    ]


def _link(task: dict[str, Any]) -> str:
    match = re.search(r"https://github\.com/[^\s]+", task.get("description", ""), re.IGNORECASE)
    return match[0].removesuffix(".") if match else ""


def _pull_of(
    task: dict[str, Any],
    store: RedisStore,
    slug: str,
    group_of: Callable[[str], record.Group | None] | None = None,
) -> str:
    link = _link(task)
    if task["id"].startswith("review-pr-"):
        return link
    if task["id"].startswith("review-mq-") and "/commit/" in link:
        head = link.rsplit("/", 1)[1]
        group = group_of(head) if group_of is not None else record.group_of(store, slug, head)
        if group and group.number and group.repository.lower() == link.rpartition("/commit/")[0].lower():
            return f"{group.repository}/pull/{group.number}"
    return ""


def _group_heads(tasks: Sequence[dict[str, Any]]) -> list[str]:
    return [
        link.rsplit("/", 1)[1]
        for task in tasks
        if task["id"].startswith("review-mq-") and "/commit/" in (link := _link(task))
    ]


def _scope_out(ledger: Any, slug: str, task_id: str, reason: str, closed: set[str]) -> list[str]:
    if task_id in closed:
        return []
    try:
        ledger._call(
            slug,
            [
                {
                    "op": "set",
                    "id": f"review-close-{uuid.uuid4().hex}",
                    "by": SENDER,
                    "path": f"tasks/{task_id}/out_of_scope",
                    "value": True,
                    "status": reason,
                    "if_state": ["open"],
                    "if_match": {"claimed_by": ""},
                }
            ],
        )
    except LedgerRefused as exc:
        print(f"review pass: the ledger refused {task_id}: {exc}", file=sys.stderr)
        return []
    closed.add(task_id)
    return [f"scoped out {task_id}: {reason}"]


def _close_pull(
    data: dict[str, Any],
    slug: str,
    doc: dict[str, Any],
    ledger: Any,
    store: RedisStore,
    closed: set[str],
    reads: ReviewReads,
) -> list[str]:
    tasks = _open_reviews(doc)
    reads.groups_of(_group_heads(tasks))
    actions: list[str] = []
    for task in tasks:
        if _pull_of(task, store, slug, reads.group_of).lower() == data["url"].lower():
            actions += _scope_out(ledger, slug, task["id"], "The pull request has merged or closed.", closed)
    return actions


def _superseded_groups(
    doc: dict[str, Any],
    store: RedisStore,
    slug: str,
    reads: ReviewReads,
) -> dict[str, str]:
    eligible = {task["id"] for task in _open_reviews(doc) if task["id"].startswith("review-mq-")}
    if not eligible:
        return {}
    remaining = eligible.copy()
    window: list[dict[str, Any]] = []
    for task in reversed(doc["tasks"]):
        if task["id"].startswith("review-mq-"):
            window.append(task)
        remaining.discard(task["id"])
        if not remaining:
            break
    reads.groups_of(_group_heads(window))
    seen: set[str] = set()
    superseded: dict[str, str] = {}
    for task in window:
        pull = _pull_of(task, store, slug, reads.group_of).lower()
        if pull in seen and task["id"] in eligible:
            superseded[task["id"]] = pull
        if pull:
            seen.add(pull)
    return superseded


def _close_group(
    data: dict[str, Any],
    slug: str,
    doc: dict[str, Any],
    ledger: Any,
    store: RedisStore,
    closed: set[str],
    reads: ReviewReads,
) -> list[str]:
    pull = _change("mq", data)[2].lower()
    actions: list[str] = []
    for task_id, superseded in _superseded_groups(doc, store, slug, reads).items():
        if superseded == pull:
            actions += _scope_out(ledger, slug, task_id, GROUP_REASON, closed)
    return actions


def _version(tag: str) -> Version | None:
    try:
        return Version(unquote(tag))
    except InvalidVersion:
        return None


def _close_release(data: dict[str, Any], slug: str, doc: dict[str, Any], ledger: Any, closed: set[str]) -> list[str]:
    current = _version(data["tag"])
    if current is None:
        return []
    versions: list[tuple[dict[str, Any], Version]] = []
    for task in doc["tasks"]:
        repository, separator, tag = _link(task).rpartition("/releases/tag/")
        if task["id"].startswith("review-rel-") and separator and repository.lower() == data["repository"].lower():
            previous = _version(tag)
            if previous is not None:
                versions.append((task, previous))
    newest = max([current, *(version for _, version in versions)])
    eligible = {task["id"] for task in _open_reviews(doc)}
    actions: list[str] = []
    for task, version in versions:
        if task["id"] in eligible and version < newest:
            actions += _scope_out(ledger, slug, task["id"], "A newer release supersedes this review.", closed)
    return actions


def _superseded_releases(doc: dict[str, Any]) -> set[str]:
    releases: list[tuple[str, str, Version]] = []
    newest: dict[str, Version] = {}
    for task in doc["tasks"]:
        if not task["id"].startswith("review-rel-"):
            continue
        repository, separator, tag = _link(task).rpartition("/releases/tag/")
        version = _version(tag)
        if not separator or version is None:
            continue
        repository = repository.lower()
        releases.append((task["id"], repository, version))
        newest[repository] = max(version, newest.get(repository, version))
    return {task_id for task_id, repository, version in releases if version < newest[repository]}


def _backfill_batch(state: ReviewState, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    after = state.coordination.marked("review-backfill", deadline=state.deadline) or ""
    ordered = sorted(tasks, key=lambda task: task["id"])
    batch = [task for task in ordered if task["id"] > after][:BATCH] or ordered[:BATCH]
    state.coordination.mark("review-backfill", batch[-1]["id"], deadline=state.deadline)
    return batch


def _backfill(
    bus: Bus,
    slug: str,
    doc: dict[str, Any],
    ledger: Any,
    store: RedisStore,
    closed: set[str],
    reads: ReviewReads,
) -> list[str]:
    superseded = _superseded_releases(doc)
    candidates = [
        task
        for task in _open_reviews(doc)
        if (task["id"].startswith(("review-pr-", "review-mq-")) or task["id"] in superseded)
        and task["id"] not in closed
    ]
    if not candidates:
        return []
    state = reads.state or ReviewState(
        bus.state(pulls.BUCKET), StoreCoordination(store, slug, SENDER), Deadline.after(60)
    )
    batch = _backfill_batch(state, candidates)
    groups = _superseded_groups(doc, store, slug, reads)
    linked = [(task, _pull_of(task, store, slug, reads.group_of)) for task in batch]
    urls = list(dict.fromkeys(url for _, url in linked if url))
    entries = state.snapshots.get_many([pulls.key(url) for url in urls]) if urls else []
    terminal = {
        url.lower()
        for url, entry in zip(urls, entries, strict=True)
        if entry is not None and json.loads(entry.value).get("state") in pulls.TERMINAL
    }
    actions: list[str] = []
    for task, url in linked:
        if task["id"] in superseded:
            reason = "A newer release supersedes this review."
        elif task["id"] in groups:
            reason = GROUP_REASON
        elif url.lower() in terminal:
            reason = "The tracked pull request has merged or closed."
        else:
            continue
        actions += _scope_out(ledger, slug, task["id"], reason, closed)
    return actions


def review_pass(
    bus: Bus,
    slug: str,
    doc: dict[str, Any],
    ledger: Any,
    now_ms: int,
    store: RedisStore,
    state: ReviewState | None = None,
) -> list[str]:
    groups: dict[str, record.Group | None] = {}

    def groups_of(heads: Sequence[str]) -> None:
        missing = [head for head in dict.fromkeys(heads) if head not in groups]
        groups.update(record.groups_of(store, slug, missing))

    def group_of(head: str) -> record.Group | None:
        return groups[head]

    reads = ReviewReads(state, group_of, groups_of)
    doc = {**doc, "tasks": list(doc["tasks"])}
    known = {str(t["id"]) for t in doc["tasks"]}
    closed: set[str] = set()
    actions: list[str] = []
    for kind, short in KINDS.items():
        consumer = bus.for_swarm(slug).events.consumer(_durable(slug, short), subject(slug, *kind.split(".")))
        deliveries = consumer.fetch(BATCH, FETCH_MS)
        oldest = _oldest(consumer.created, now_ms)
        for delivery in deliveries:
            if delivery.event.time >= oldest:
                data = cast(dict[str, Any], delivery.event.data)  # pragma: no mutate
                if kind in ("pull.merged", "pull.closed"):
                    actions += _close_pull(data, slug, doc, ledger, store, closed, reads)
                else:
                    _remember(store, slug, short, data)
                    actions += _queue(delivery, short, slug, doc, ledger, known)
                    if short == "rel":
                        actions += _close_release(data, slug, doc, ledger, closed)
                    elif short == "mq":
                        actions += _close_group(data, slug, doc, ledger, store, closed, reads)
            delivery.ack()
    return actions + _backfill(bus, slug, doc, ledger, store, closed, reads)


def _oldest(created: int | None, now_ms: int) -> int:
    """The oldest event time the review pass queues: the replay window start, or the consumer's creation when that
    is earlier, so a backlog published after the consumer exists is never cut by the window, and never older than
    the backlog cap, because a swarm paused for days would otherwise queue a review for every change of that
    period."""
    window = now_ms - REPLAY_MS
    return window if created is None else max(now_ms - BACKLOG_MS, min(created, window))


def _review_pass(tick: Any, get: Callable[[str], Any]) -> list[str]:
    """Return the actions of the review pass step, given the tick module and a reader of the pass state; the step
    is inert unless the swarm runs with a review lane cap above zero on a shared bus."""
    bus = _bus()
    if bus is None:
        return []
    config = get("store").config(get("slug"))
    if config.state not in ACTIVE or config.max_review <= 0:
        return []
    state = ReviewState(_hub_bus().state(pulls.BUCKET), get("tools").coordination, get("deadline"))
    return review_pass(bus, get("slug"), get("doc"), get("ledger"), tick.now_ms(), get("store"), state)


registry.register(
    CallStep(
        "review pass",
        "wrapper phases",
        held(_review_pass),
        needs=frozenset(),
        reads=hook_domains("doc"),
        writes=frozenset(),
        lane=Lane("tick"),
        effects=frozenset({"ledger", "coordination"}),
        feature="swarm-review-trigger",
    )
)
