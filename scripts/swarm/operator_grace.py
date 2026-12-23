"""The operator's 300 second grace: a live master is not replaced, recycled or closed while the operator messaged
it inside the window, even once a handoff is accepted or a message arrives after the handoff finished. A master
still working the turn his last message started finishes that turn first, a hung turn held by this stays with the
existing stall watch. ``idle.last_prompt`` is the counter (stamped only for prompts the operator actually typed,
never a swarm delivery, cron, wake or task notification); every path that would end or replace a live master asks
``held`` first. A master whose process or login is already dead, or a swarm the operator stopped himself, never
asks this guard.
"""

from dataclasses import replace
from typing import Any

from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.swarm import idle
from scripts.swarm.store import MASTER, RedisStore

GRACE_MS = 300_000
GRACE_S = GRACE_MS // 1000


def held(redis: Any, slug: str, name: str, now_ms: int, respect_turn: bool = False) -> bool:
    """True while the operator messaged ``name`` inside the grace window, or, with ``respect_turn``, while it is
    still working the turn his last message started."""
    last = idle.last_prompt(redis, slug, name)
    if last is None:
        return False
    if now_ms - last < GRACE_MS:
        return True
    if not respect_turn:
        return False
    beat = idle.heartbeat(redis, slug, name)
    return bool(beat) and beat.get("state") == idle.WORKING


def handoff_response(held: bool) -> tuple[str, str]:
    """The cmd_handoff state and next-step text for whether the handoff was held for the grace window."""
    if held:
        return "handoff-held", (
            f"operator grace: continue as master until the operator has been quiet {GRACE_S} seconds; "
            "the handoff completes itself then, with no second handoff command"
        )
    return "handoff", "stop now; a successor continues from your document"


def _key(store: RedisStore, slug: str, name: str) -> str:
    return store.key(slug, "operator-grace-handoff", name)


def hold_handoff(store: RedisStore, slug: str, name: str, now_ms: int) -> None:
    """Record that ``name``'s accepted handoff is held for the grace window, to finish by itself later. No TTL: the
    marker lives exactly as long as the handoff stays pending, cleared only once it finishes."""
    store.redis.set(_key(store, slug, name), now_ms)


def handoff_held(store: RedisStore, slug: str, name: str) -> bool:
    return store.redis.get(_key(store, slug, name)) is not None


def finish_held_handoffs(slug: str, store: RedisStore, now_ms: int) -> list[str]:
    """Finish every live master's handoff whose grace window has passed and whose turn, if any, has ended, with no
    second handoff command."""
    actions = []
    for agent in store.agents(slug):
        if agent.lane != MASTER or agent.state == "finished" or not handoff_held(store, slug, agent.name):
            continue
        if held(store.redis, slug, agent.name, now_ms, respect_turn=True):
            continue
        store.redis.delete(_key(store, slug, agent.name))
        store.put_agent(slug, replace(agent, state="finished"))
        exits.settle(InboxStore(store.redis), agent.name, agent.seat, "handed off its seat")
        actions.append(f"completed {agent.name}'s handoff held for the operator grace window")
    return actions
