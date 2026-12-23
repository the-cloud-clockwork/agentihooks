"""The operator's 300 second grace: a live master is not replaced, recycled or closed while the operator messaged
it inside the window, even once a handoff is accepted. ``idle.last_prompt`` is the counter (stamped only for
prompts the operator actually typed, never a swarm delivery, cron, wake or task notification); every path that
would end or replace a live master asks ``held`` first. A master whose process or login is already dead, or a
swarm the operator stopped himself, never asks this guard.
"""

from dataclasses import replace
from typing import Any

from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.swarm import idle
from scripts.swarm.store import MASTER, RedisStore

GRACE_MS = 300_000
GRACE_S = GRACE_MS // 1000


def held(redis: Any, slug: str, name: str, now_ms: int) -> bool:
    """True while the operator messaged ``name`` inside the grace window."""
    last = idle.last_prompt(redis, slug, name)
    return last is not None and now_ms - last < GRACE_MS


def _key(store: RedisStore, slug: str, name: str) -> str:
    return store.key(slug, "operator-grace-handoff", name)


def hold_handoff(store: RedisStore, slug: str, name: str, now_ms: int) -> None:
    """Record that ``name``'s accepted handoff is held for the grace window, to finish by itself later."""
    store.redis.set(_key(store, slug, name), now_ms, ex=idle.BEAT_TTL_S)


def handoff_held(store: RedisStore, slug: str, name: str) -> bool:
    return store.redis.get(_key(store, slug, name)) is not None


def finish_held_handoffs(slug: str, store: RedisStore, now_ms: int) -> list[str]:
    """Finish every live master's handoff whose grace window has passed, with no second handoff command."""
    actions = []
    for agent in store.agents(slug):
        if agent.lane != MASTER or agent.state == "finished" or not handoff_held(store, slug, agent.name):
            continue
        if held(store.redis, slug, agent.name, now_ms):
            continue
        store.redis.delete(_key(store, slug, agent.name))
        store.put_agent(slug, replace(agent, state="finished"))
        exits.settle(InboxStore(store.redis), agent.name, agent.seat, "handed off its seat")
        actions.append(f"completed {agent.name}'s handoff held for the operator grace window")
    return actions
