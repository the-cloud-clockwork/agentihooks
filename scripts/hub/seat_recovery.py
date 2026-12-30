import hashlib
import json
from collections.abc import Callable
from typing import Any, Protocol

from scripts import seat_priority
from scripts.hive import account_priority, hive_state
from scripts.hub import seat_handover
from scripts.inbox.store import DuplicateItem, InboxStore
from scripts.swarm import expert_lineage
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.store import AgentRecord, RedisStore

OVERDUE_MS = 120_000
POLL_MS = 10_000


class AccountBuckets(Protocol):
    def __call__(self) -> Any: ...

    def accounts(self, hives: list[str]) -> list[str]: ...


def _accounts(bucket: AccountBuckets, hives: list[str]) -> list[tuple[str, seat_priority.Wait]]:
    if not hives:
        return []
    keys = bucket.accounts(hives)
    state = bucket()
    return [
        (f"account:{key}", wait)
        for key, entry in zip(keys, state.get_many(keys))
        if entry is not None
        for wait in account_priority.waits(json.loads(entry.value))
    ]


def _seated(slug: str, request: seat_priority.Request, agents: list[AgentRecord]) -> bool:
    return any(
        agent.state not in TERMINAL_STATES
        and bool({request.member, request.identity} & {f"{slug}/{agent.task}", f"{slug}/{agent.execution_id}"})
        for agent in agents
    )


def _notice(store: RedisStore, slug: str, wait: seat_priority.Wait, episode: int) -> None:
    request = wait.request
    identity = hashlib.sha256(f"{slug}:{request.identity}:{episode}".encode()).hexdigest()[:12]
    inbox = InboxStore(store.redis)
    if store.redis.exists(inbox.key("item", identity)):
        return
    kind = seat_priority.of_agent(request.lane, request.profile)
    text = f"The {kind} seat {request.member} has waited two minutes. Admission refuses it: {wait.reason}"
    try:
        inbox.send("swarm", f"master@{slug}", text, ref=f"seat-priority-overdue:{episode}", item_id=identity)
    except DuplicateItem:
        pass


def _report(
    store: RedisStore,
    slug: str,
    waits: list[seat_priority.Wait],
    now: int,
    guard: Callable[[], bool],
) -> int:
    key = store.key(slug, "seat-priority-overdue")
    previous = {owner: json.loads(raw) for owner, raw in store.redis.hgetall(key).items()}
    agents = store.agents(slug)
    current: dict[str, seat_priority.Wait] = {}
    for wait in sorted(waits, key=lambda row: (row.request.rank, row.since)):
        if wait.request.rank < 2 and not _seated(slug, wait.request, agents):
            current.setdefault(wait.request.identity, wait)
    due = now + POLL_MS
    for owner, wait in current.items():
        episode = previous.get(owner)
        if episode is None:
            episode = {
                "since": wait.since,
                "notified": False,
                "id": store.redis.incr(store.key(slug, "seat-priority-episode-sequence")),
            }
        deadline = int(episode["since"]) + OVERDUE_MS
        if deadline > now:
            due = min(due, deadline)
        elif not episode["notified"] and guard():
            _notice(store, slug, wait, int(episode["id"]))
            episode["notified"] = True
        store.redis.hset(key, owner, json.dumps(episode))
    for owner in previous.keys() - current.keys():
        store.redis.hdel(key, owner)
    return due


def run(
    store: RedisStore,
    slugs: list[str],
    now: int,
    bucket: AccountBuckets,
    guard: Callable[[], bool],
    safe: Callable[[str, AgentRecord], bool] | None = None,
) -> int:
    pending = [*seat_priority.pending(store.redis), *_accounts(bucket, hive_state.index(store.redis))]
    if safe is not None:
        seat_handover.recover(store, slugs, pending, now, bucket, guard, safe)
    due = now + POLL_MS
    for slug in slugs:
        if store.config(slug).state != "running":
            continue
        waits = [wait for _, wait in pending if wait.request.member.startswith(f"{slug}/")]
        waits.extend(
            seat_priority.Wait(
                seat_priority.Request(f"{slug}/{name}", "expert"),
                int(row.get("since", row["at"])),
                str(row["reason"]),
            )
            for name, row in expert_lineage.launch_waits_durable(store, slug).items()
        )
        due = min(due, _report(store, slug, waits, now, guard))
    return due
