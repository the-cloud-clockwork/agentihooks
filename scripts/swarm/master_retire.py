from __future__ import annotations

import json
import os
from typing import Any, cast

from scripts.inbox import exits
from scripts.inbox.store import CLOSED, Contended, InboxError, InboxStore
from scripts.swarm import operator_grace
from scripts.swarm.store import MASTER, AgentRecord, RedisStore

MINUTES = "AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES"
REF = "master-retire-handoff"
CLOSE_ATTEMPTS = 3
ASK = (
    "The swarm is retiring you: {reason}. Write your Handoff v2 now with the handoff skill and submit it with "
    "agentihooks swarm {slug} handoff <doc>, then stop; your successor starts from it. "
    "Without a handoff the swarm retires you in {minutes} minutes."
)


def wait_minutes(env=os.environ) -> float:
    return float(env.get(MINUTES, "5"))


def _key(store: RedisStore, slug: str) -> str:
    return store.key(slug, "master-retire-requests")


def hold(store: RedisStore, slug: str, agent: AgentRecord, reason: str, live: bool, now_ms: int) -> str:
    """Empty when the tick may retire the agent now, else the action that holds a live master for its handoff."""
    if operator_grace.keeps(store, slug, agent, live, now_ms):
        return f"holding {agent.name} in its seat: {operator_grace.TALKING}"
    minutes = wait_minutes()
    if agent.lane != MASTER or not live or agent.state in {"finished", "starting"} or minutes <= 0:
        forget(store, slug, agent.name)
        return ""
    raw = store.redis.hget(_key(store, slug), agent.name)
    if raw is None:
        text = ASK.format(reason=reason, slug=slug, minutes=f"{minutes:g}")
        inbox = InboxStore(store.redis, keep_seat=True)
        item = inbox.send(exits.BY, agent.name, text, ref=f"{REF}:{now_ms}")
        request = {"at": now_ms, "reason": reason, "item": item.id, "world": inbox.world or inbox.home(agent.name)}
        store.redis.hset(_key(store, slug), agent.name, json.dumps(request))
        return f"asked {agent.name} for a handoff before retiring it: {reason}"
    if now_ms - json.loads(raw)["at"] < minutes * 60 * 1000:
        return f"waiting on {agent.name}'s handoff before retiring it: {reason}"
    forget(store, slug, agent.name)
    return ""


def forget(store: RedisStore, slug: str, name: str, why: str = "the master handed off or was retired") -> bool:
    raw = store.redis.hget(_key(store, slug), name)
    if raw is None:
        return False
    store.redis.hdel(_key(store, slug), name)
    request = json.loads(raw)
    inbox = InboxStore(store.redis, world=request.get("world"))
    for _ in range(CLOSE_ATTEMPTS):
        try:
            item = inbox.get(request["item"])
            if item.state not in CLOSED:
                inbox.close(item.id, exits.BY, "done", why)
        except Contended:
            continue
        except InboxError:
            pass
        break
    return True


def asked(store: RedisStore, slug: str, names: list[str]) -> set[str]:
    """The names that were asked to retire for a reason, read in one request."""
    raws: list[str | None] = cast(Any, store).redis.hmget(_key(store, slug), names) if names else []
    return {name for name, raw in zip(names, raws, strict=True) if raw and json.loads(raw)["reason"]}


def reason(store: RedisStore, slug: str, name: str) -> str:
    raw = store.redis.hget(_key(store, slug), name)
    return json.loads(raw)["reason"] if raw else ""


def request(store: RedisStore, slug: str, agent: AgentRecord) -> dict[str, Any]:
    raw = store.redis.hget(_key(store, slug), agent.name)
    return json.loads(raw) if raw else {}


def ask(
    store: RedisStore,
    slug: str,
    agent: AgentRecord,
    reason: str,
    text: str,
    now_ms: int,
    metadata: dict[str, Any] | None = None,
) -> bool:
    from scripts.inbox.store import DuplicateItem, new_item_id

    inbox = InboxStore(store.redis, keep_seat=True)
    record = {
        "at": now_ms,
        "reason": reason,
        "item": new_item_id(),
        "world": inbox.world or inbox.home(agent.name),
        "started_at": agent.started_at,
        "execution_id": agent.execution_id,
        **(metadata or {}),
    }
    if not store.redis.hsetnx(_key(store, slug), agent.name, json.dumps(record)):
        record = request(store, slug, agent)
        if (record.get("reason"), record.get("started_at"), record.get("execution_id")) != (
            reason,
            agent.started_at,
            agent.execution_id,
        ):
            return False
        inbox = InboxStore(store.redis, world=record.get("world"), keep_seat=True)
        try:
            inbox.get(record["item"])
            return False
        except InboxError:
            pass
    try:
        inbox.send(exits.BY, agent.name, text, ref=f"{REF}:{record['at']}", task=agent.task, item_id=record["item"])
    except DuplicateItem:
        return False
    return True
