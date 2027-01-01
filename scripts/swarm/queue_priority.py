import json
import os
import subprocess
import uuid
from collections.abc import Callable, Collection
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from scripts.inbox.store import InboxError, InboxStore
from scripts.swarm import (
    freeze,
    lab_control,
    merge_queue,
    merge_release,
    queue_admission,
    queue_record,
    ready,
    staged_compatibility,
)
from scripts.swarm.ledger_client import LedgerOffline
from scripts.swarm.store import RedisStore, SwarmError
from scripts.swarm_ledger import ledger_alerts
from scripts.swarm_ledger.repository import hierarchy
from scripts.swarm_ledger.repository.live_rows import ancestry, covers

ALERT_SOURCE = ledger_alerts.MERGE

DISPLACED = "queue-priority-displaced"
DEFERRED = "queue-priority-deferred"
DEFERRED_NOTE = "the ledger went offline during this pass; the next queue priority refresh decides it"
SWARM = "swarm"
ACTIVE = "queue-priority-active"
ACTIVE_S = 3600
ORDER = "merge-priority-order"


class Displaced:
    def __init__(self, store: RedisStore, slug: str):
        self.redis = store.redis
        self.key = store.key(slug, DISPLACED)
        self.order = store.key(slug, ORDER)

    def add(self, pull: dict) -> None:
        self.redis.hset(self.key, pull["url"], json.dumps({**pull, "order": self.redis.incr(self.order)}))

    def discard(self, url: str) -> None:
        self.redis.hdel(self.key, url)

    def mark(self, pull: dict) -> None:
        self.redis.hset(self.key, pull["url"], json.dumps({**pull, "notified": True}))

    def pulls(self) -> list[dict]:
        found = [json.loads(raw) for raw in self.redis.hgetall(self.key).values()]
        return sorted(found, key=lambda pull: pull["order"])


class Deferred:
    """The pull requests whose automatic priority a pass deferred because the ledger went offline during it."""

    def __init__(self, store: RedisStore, slug: str) -> None:
        self.redis = store.redis
        self.key = store.key(slug, DEFERRED)

    def add(self, url: str) -> None:
        self.redis.sadd(self.key, url)

    def discard(self, url: str) -> None:
        self.redis.srem(self.key, url)

    def urls(self) -> list[str]:
        found: set[str] = self.redis.smembers(self.key)
        return sorted(found)


class Busy(SwarmError):
    pass


def stale(holder: str, hive: str) -> bool:
    parts = holder.rsplit(":", 2)
    return len(parts) == 3 and parts[0] == hive and parts[1].isdigit() and not Path(f"/proc/{parts[1]}").exists()


@contextmanager
def exclusive(store: RedisStore, slug: str):
    from scripts.swarm.commands import hive_id

    hive = hive_id()
    key, token = store.key(slug, ACTIVE), f"{hive}:{os.getpid()}:{uuid.uuid4().hex}"
    holder = store.redis.get(key)
    if holder is not None and stale(holder, hive):
        store.redis.delete(key)
    if not store.redis.set(key, token, nx=True, ex=ACTIVE_S):
        raise Busy("another merge queue priority is running; try again when it ends")
    try:
        yield
    finally:
        if store.redis.get(key) == token:
            store.redis.delete(key)


def owners(tasks: list[dict], urls: Collection[str]) -> list[dict]:
    return [
        task
        for task in tasks
        if task.get("pr_url") in urls
        and task.get("claimed_by")
        and task.get("state") != "done"
        and not ready.awaiting(task)
    ]


def settled(raw: dict | None) -> bool:
    return raw is None or raw["state"] != "OPEN" or raw["baseRefName"] != "dev" or raw["mergeQueueEntry"] is not None


def blocker(raw: dict, head: str) -> str:
    if raw.get("isDraft"):
        return "it became a draft"
    if raw["headRefOid"] != head:
        return "its head moved"
    if raw.get("mergeable") == "CONFLICTING":
        return "it has merge conflicts with dev"
    return ""


def leave_out(store: RedisStore, tasks: list[dict], url: str, head: str, reason: str) -> str:
    queue_record.Journal(url).write("priority-requeue-skipped", url, head, None, None, reason=reason)
    for task in owners(tasks, [url]):
        InboxStore(store.redis).send(
            "swarm",
            task["claimed_by"],
            f"Your pull request {url} left the merge queue in an interrupted priority and stays out "
            f"because {reason}. Queue it again once its checks pass.",
            fyi=True,
        )
    return f"left {url} out of the merge queue after an interrupted priority: {reason}"


def retrying(store: RedisStore, tasks: list[dict], displaced: Displaced, pull: dict, reason: str) -> None:
    claimants = [task["claimed_by"] for task in owners(tasks, [pull["url"]])]
    if pull.get("notified") or not claimants:
        return
    try:
        for claimant in claimants:
            InboxStore(store.redis).send(
                "swarm",
                claimant,
                f"Your pull request {pull['url']} left the merge queue in a priority and could not be queued "
                f"again: {reason}. The swarm retries it at the end of the queue on every refresh until it is back "
                "or stays out for a reason.",
                fyi=True,
            )
    except InboxError:
        return
    displaced.mark(pull)


def requeue(store: RedisStore, slug: str, tasks: list[dict], ledger: Any = None) -> list[str]:
    displaced, actions = Displaced(store, slug), []
    for pull in displaced.pulls():
        url, head = pull["url"], pull["headRefOid"]
        try:
            raw = merge_queue.graphql(merge_queue.STATE, {"url": url}, subprocess.run)["resource"]
            if settled(raw):
                displaced.discard(url)
            elif reason := blocker(raw, head):
                actions.append(leave_out(store, tasks, url, head, reason))
                displaced.discard(url)
            else:
                staged_compatibility.require(url, head, raw.get("body") or "", subprocess.run)
                with queue_admission.using(store.config(slug).merge_groups):
                    result = queue_admission.enqueue(
                        lambda: merge_queue.building(url),
                        lambda: merge_queue.graphql(
                            merge_queue.QUEUE, {"id": pull["id"], "head": head}, subprocess.run
                        ),
                    )
                if result.get("waiting"):
                    actions.append(f"waiting to requeue {url}: {result['waiting']}")
                    continue
                displaced.discard(url)
                queue_record.Journal(url).write("priority-requeue", url, head, None, None)
                actions.append(f"requeued {url} left out of the merge queue by an interrupted priority")
        except (SwarmError, InboxError) as exc:
            if ledger is not None:
                ledger.raise_alert(slug, ALERT_SOURCE, f"Could not requeue {url}: {exc}")
            actions.append(f"could not requeue {url} after an interrupted priority: {exc}")
            retrying(store, tasks, displaced, pull, str(exc))
    return actions


def apply(
    store: RedisStore,
    slug: str,
    url: str,
    sender: str,
    tasks: list[dict],
    journal: queue_record.Journal,
    lift: bool = False,
) -> dict:
    with exclusive(store, slug), queue_admission.using(store.config(slug).merge_groups):
        return reorder(store, slug, url, sender, tasks, journal, lift=lift)


def reorder(
    store: RedisStore,
    slug: str,
    url: str,
    sender: str,
    tasks: list[dict],
    journal: queue_record.Journal,
    lift: bool,
) -> dict:
    lab_url = store.config(slug).lab_url
    result = merge_queue.prioritize(
        url,
        journal=journal,
        displaced=Displaced(store, slug),
        lift=lift,
        lab=lambda head: lab_control.acknowledge(lab_url, head, os.environ),
    )
    for task in owners(tasks, result["displaced"]):
        InboxStore(store.redis).send(
            sender,
            task["claimed_by"],
            f"Your pull request {task['pr_url']} was requeued in its original order after priority request {url}.",
            fyi=True,
        )
    if result["errors"]:
        requeue(store, slug, tasks)
        raise SwarmError("; ".join(result["errors"]))
    return result


def request(store: RedisStore, slug: str, url: str, sender: str, tasks: list[dict], lift: bool) -> dict:
    merge_release.refuse(tasks, url)
    journal = queue_record.Journal(url)
    if lift:
        journal.write("priority-lift", url, "", None, None)
    return apply(store, slug, url, sender, tasks, journal, lift=lift)


def remembered[T](read: Callable[[str], T]) -> Callable[[str], T]:
    """``read`` asked once per key, its refusal included: a later ask for the same key answers or raises what the
    first ask did."""
    seen: dict[str, T | OSError] = {}

    def once(key: str) -> T:
        if key not in seen:
            try:
                seen[key] = read(key)
            except OSError as exc:
                seen[key] = exc
        found = seen[key]
        if isinstance(found, OSError):
            raise found
        return found

    return once


def lineage(
    above: Callable[[str], list[dict[str, Any]]], item: Callable[[str], dict[str, Any] | None], task: dict[str, Any]
) -> dict[str, tuple[str, str | None]]:
    """The hierarchy nodes the ancestry of one task walks, read through the entitlement's readers: the rows above its
    own node and, when it was merged, the merged into task's node and the rows above it."""
    rows = above(f"tasks/{task['id']}")
    merged = item(task["merged_into"]) if task.get("merged_into") else None
    if merged is not None:
        node = f"tasks/{task['merged_into']}"
        parent = hierarchy.parent("tasks", merged)  # pyright: ignore[reportUnknownMemberType]
        own = {"node": node, "kind": hierarchy.KINDS["tasks"], "parent": parent}
        rows = [*rows, own, *above(node)]
    return {row["node"]: (row["kind"], row["parent"]) for row in rows}


def covering(
    ledger: Any, slug: str, tasks: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], OSError | None]:
    """The tasks whose covering focus read answered, the focus records covering them and the last
    refusal: a task whose read is refused is left out, never judged without the records that cover it."""
    answered: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    refused: OSError | None = None
    for task in tasks:
        try:
            rows: list[dict[str, Any]] = ledger.freezes_covering(slug, task["id"])
        except OSError as exc:
            refused = exc
            continue
        answered.append(task)
        records.extend(rows)
    return answered, records, refused


def entitled(ledger: Any, slug: str, tasks: list[dict[str, Any]]) -> bool:
    """Whether a task naming the pull request is urgent or sits under a focus, for a follow up an operator
    ordered one. Each task is judged as its hierarchy read returns, each node is read once, and a task whose covering
    focus or hierarchy read is refused is passed over; a refusal is raised only when no other task is entitled."""
    if any(task.get("rank") == "urgent" for task in tasks):
        return True
    judged, records, refused = covering(ledger, slug, tasks)
    focus = [record for record in records if record.get("verb") == "focus"]

    @remembered
    def above(node: str) -> list[dict[str, Any]]:
        return ledger.ancestors(slug, node)

    @remembered
    def item(task_id: str) -> dict[str, Any] | None:
        return ledger.task(slug, task_id)

    for task in judged if focus else []:
        try:
            graph = lineage(above, item, task)
        except OSError as exc:
            refused = exc
            continue
        chain = ancestry(task, graph)
        lifting = [record for record in focus if not task.get("follow_up") or freeze.ordered(record)]
        if any(covers(record["target"], task, chain) for record in lifting):
            return True
    if refused is not None:
        raise refused
    return False


def automatic(store: RedisStore, slug: str, url: str, ledger: Any) -> dict[str, Any] | None:
    """Move a pull request that just entered the merge queue ahead of the waiting entries when its task is urgent or
    focused, leaving the groups under test in place; None when no such task names it. When the ledger goes offline
    during the pass the decision is deferred to the next refresh."""
    from scripts.storage.errors import NotPermitted

    try:
        tasks: list[dict[str, Any]] = ledger.tasks_targeting(slug, url)
        if not entitled(ledger, slug, tasks):
            return None
    except LedgerOffline:
        Deferred(store, slug).add(url)
        return {"url": url, "deferred": DEFERRED_NOTE}
    try:
        return apply(store, slug, url, SWARM, tasks, queue_record.Journal(url))
    except (SwarmError, NotPermitted) as exc:
        return {"url": url, "errors": [str(exc)]}


def undefer(store: RedisStore, slug: str, ledger: Any) -> list[str]:
    """Apply the priority each deferred pull request still earns while it waits in the merge queue and drop the rest;
    a ledger still offline keeps them for the next refresh."""
    deferred, actions = Deferred(store, slug), list[str]()
    for url in deferred.urls():
        try:
            raw = merge_queue.graphql(merge_queue.STATE, {"url": url}, subprocess.run)["resource"]
            if raw is not None and raw["mergeQueueEntry"] is not None:
                tasks: list[dict[str, Any]] = ledger.tasks_targeting(slug, url)
                if entitled(ledger, slug, tasks):
                    reorder(store, slug, url, SWARM, tasks, queue_record.Journal(url), lift=False)
                    actions.append(f"applied the queue priority an offline pass deferred to {url}")
        except LedgerOffline:
            return actions
        except (SwarmError, InboxError, OSError) as exc:
            actions.append(f"could not apply the queue priority an offline pass deferred to {url}: {exc}")
        deferred.discard(url)
    return actions


def refresh(store: RedisStore, slug: str, tasks: list[dict[str, Any]], ledger: Any = None) -> list[str]:
    try:
        with exclusive(store, slug):
            actions = requeue(store, slug, tasks, ledger)
            return actions if ledger is None else actions + undefer(store, slug, ledger)
    except Busy as exc:
        return [f"merge queue priority waits: {exc}"]
