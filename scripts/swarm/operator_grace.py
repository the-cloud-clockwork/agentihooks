"""The operator's 300 second grace: a live master keeps its seat and its pane while the operator talks to it.

The counter is ``idle.last_prompt``, which only words he typed restart; a swarm delivery, a cron, a wake or a task
notification never does. Past 300 seconds the master still stays until the turn his message started ends, unless its
session shows no tool call for the minutes after which the stall check calls a master stalled. Every path that would
end or replace a live master asks this module first; a dead one is replaced at once.

His last word wins between keep going and a handoff: keep going takes back a handoff accepted before it, his handoff
word after it makes the same handoff count again.
"""

import time
from collections.abc import Container, Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.swarm import idle, typed_time
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmError

if TYPE_CHECKING:
    from scripts.swarm.health.findings import Finding

GRACE_MS = 300_000
GRACE_S = GRACE_MS // 1000
LATE_MS = 120_000
KIND = "held handoff"
HANDED_OFF = "handed off its seat"
HANDED, LEFT = "operator-grace-handoff", "operator-grace-left"
TALKING = f"the operator messaged it inside the last {GRACE_S}s or still waits for its answer"
STAYS = "{name} stays in its seat: " + TALKING + "; try again later"
ENDED = ("handoff", "stop now; a successor continues from your document")
HELD = (
    "handoff-held",
    "continue as master and answer the operator; your handoff is accepted and completes itself once he has been quiet "
    f"{GRACE_S} seconds and your answer is finished, with no second handoff command",
)


def held(redis: Any, slug: str, name: str, now_ms: int) -> bool:
    """Whether the operator typed to ``name`` inside the grace, or the answer to his last message is still running.
    The newer of the store's time and the one kept on this machine counts; a store that cannot be read holds."""
    from scripts.storage.errors import StoreError

    try:
        return now_ms < freed_at(redis, slug, name)
    except StoreError:
        return True


def talks(slug: str, name: str, redis: Any = None) -> bool:
    """``held`` now, asked on the master's own machine: with no store to read, the time kept there decides."""
    from scripts.swarm import store

    now_ms = time.time_ns() // 1_000_000
    try:
        redis = store.connect().redis if redis is None else redis
    except SwarmError:
        last = typed_time.last(slug, name)
        return last is not None and now_ms < last + GRACE_MS
    return held(redis, slug, name, now_ms)


def freed_at(redis: Any, slug: str, name: str) -> int:
    """When his last message stops holding ``name``; 0 when he never typed to it."""
    times = (idle.last_prompt(redis, slug, name), typed_time.last(slug, name))
    last = max((at for at in times if at is not None), default=None)
    if last is None:
        return 0
    return released_at(last, idle.last_answer(redis, slug, name), idle.heartbeat(redis, slug, name))


def released_at(last: int, answered: int | None, beat: dict[str, Any] | None) -> int:
    """The rule for the master of a ledger swarm and of a quick one: a message typed at ``last`` holds it for 300
    seconds, and not less than until its answer ended or its session hung."""
    from scripts.swarm.health import findings as health

    if answered is not None and answered >= last:
        ended = answered
    elif beat is None or (beat["state"] == idle.IDLE and beat["at"] >= last):
        ended = last
    else:
        quiet: int = health.limits().stalled_minutes  # pyright: ignore[reportUnknownMemberType]
        ended = (last if beat["state"] == idle.IDLE else beat["at"]) + quiet * health.MINUTE_MS
    return max(last + GRACE_MS, ended)


def keeps(store: RedisStore, slug: str, agent: AgentRecord, live: bool, now_ms: int) -> bool:
    """Whether ``agent`` is a live master the operator still talks to."""
    return live and agent.lane == MASTER and held(store.redis, slug, agent.name, now_ms)


def sits(store: RedisStore, slug: str, agent: AgentRecord, live: bool, now_ms: int) -> bool:
    """Whether a master whose handoff finished its record still sits: ``keeps`` holds it, or his keep going took that
    handoff back."""
    return keeps(store, slug, agent, live, now_ms) or (live and agent.lane == MASTER and withdrawn(store, slug, agent))


def staying(
    store: RedisStore, slug: str, agents: Iterable[AgentRecord], live: Container[str], now_ms: int
) -> list[str]:
    """The names among ``agents`` of the live masters the operator still talks to."""
    return [agent.name for agent in agents if keeps(store, slug, agent, agent.name in live, now_ms)]


def seats(store: RedisStore, slug: str, live: Container[str], now_ms: int) -> dict[str, str]:
    """The master seats, with their master, whose handed off master stays while the operator talks to it."""
    return {
        agent.seat: agent.name
        for agent in store.agents(slug)  # pyright: ignore[reportUnknownMemberType]
        if agent.state == "finished" and sits(store, slug, agent, agent.name in live, now_ms)
    }


def refuse(store: RedisStore, slug: str, agents: Iterable[AgentRecord], live: Container[str], now_ms: int) -> None:
    """Refuse a command that would end one of ``agents`` while the operator talks to it."""
    if names := staying(store, slug, agents, live, now_ms):
        raise SwarmError(STAYS.format(name=names[0]))


def lifted_at(redis: Any, slug: str, name: str) -> int:
    """When he last typed keep going to ``name``; 0 when his handoff word came after it or he said neither."""
    at, word = max(idle.last_order(redis, slug, name), typed_time.last_word(slug, name))
    return at if word == idle.KEEP else 0


def withdraws(kept_at: int, handed_at: int | None) -> bool:
    """Whether a keep going typed at ``kept_at`` takes back the handoff accepted at ``handed_at``."""
    return handed_at is not None and kept_at >= handed_at


def withdrawn(store: RedisStore, slug: str, agent: AgentRecord) -> bool:
    """Whether his keep going took back the handoff of ``agent``, until his handoff word makes it count again. One
    that already finished its record is taken back only while no successor sits."""
    handed = _at(store, slug, agent, LEFT if agent.state == "finished" else HANDED)
    if handed is None or not withdraws(lifted_at(store.redis, slug, agent.name), handed):
        return False
    listed: list[AgentRecord] = store.agents(slug) if agent.state == "finished" else []  # pyright: ignore[reportUnknownMemberType]
    return not any(one.seat == agent.seat and one.name != agent.name and one.state != "finished" for one in listed)


def _key(store: RedisStore, slug: str, name: str, kind: str) -> str:
    return store.key(slug, kind, name)


def _at(store: RedisStore, slug: str, agent: AgentRecord, kind: str) -> int | None:
    raw = store.redis.get(_key(store, slug, agent.name, kind)) if agent.lane == MASTER else None
    return int(raw) if raw else None


def hand_off(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> None:
    """End ``agent`` after its accepted handoff, or mark that handoff for ``due`` while the operator talks to it."""
    if agent.lane == MASTER:
        typed_time.keep_handed(slug, agent.name, now_ms)
    if keeps(store, slug, agent, True, now_ms):
        store.redis.set(_key(store, slug, agent.name, HANDED), now_ms)
    else:
        _finish(store, slug, agent, now_ms)


def answer(store: RedisStore, slug: str, agent: AgentRecord) -> tuple[str, str]:
    """The state and the next step the handoff command prints."""
    return ENDED if _at(store, slug, agent, HANDED) is None else HELD


def answering(slug: str, name: str, now_ms: int) -> bool:
    """Whether ``name``, asking for a tool on this machine, handed off and stays only to answer the operator, so its
    context limit takes no tool away. Only what this machine kept is read, so the gate asks no store."""
    handed, typed = typed_time.handed(slug, name), typed_time.last(slug, name)
    at, word = typed_time.last_word(slug, name)
    if handed is None or typed is None or (word == idle.KEEP and withdraws(at, handed)):
        return False
    return now_ms < released_at(typed, typed_time.answered(slug, name), {"state": idle.WORKING, "at": now_ms})


def due(store: RedisStore, slug: str, agent: AgentRecord, live: bool, now_ms: int) -> AgentRecord:
    """``agent``, finished when it is a master whose marked handoff nothing holds or took back any longer, and working
    again when his keep going came after a handoff that had already finished it."""
    if agent.state == "finished":
        return _taken_back(store, slug, agent, now_ms) if live else agent
    marked = _at(store, slug, agent, HANDED)
    if marked is None or keeps(store, slug, agent, live, now_ms) or (live and withdrawn(store, slug, agent)):
        return agent
    return _finish(store, slug, agent, marked)


def _taken_back(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> AgentRecord:
    """``agent`` working again after his keep going took back the handoff that finished it. A record without an
    execution identity stays finished, and ``keeps`` holds it."""
    if not withdrawn(store, slug, agent):
        return agent
    store.revive_agent(slug, replace(agent, state="working"))
    listed: list[AgentRecord] = store.agents(slug)  # pyright: ignore[reportUnknownMemberType]
    back = next((one for one in listed if one.name == agent.name), agent)
    if store.seats.left(agent.name, agent.seat):
        store.seats.occupy(agent.seat, agent.name, now_ms)
    left = _at(store, slug, agent, LEFT)
    if back.state != "finished" and left is not None:
        store.redis.set(_key(store, slug, agent.name, HANDED), left)
        store.redis.delete(_key(store, slug, agent.name, LEFT))
    return back


def findings(store: RedisStore, slug: str, now_ms: int) -> list["Finding"]:
    """Each held handoff the tick should have completed two minutes ago or more."""
    from scripts.swarm.health.findings import MINUTE_MS, Finding

    found: list[Finding] = []
    for agent in store.agents(slug):  # pyright: ignore[reportUnknownMemberType]
        marked = _at(store, slug, agent, HANDED)
        if marked is None or agent.state == "finished" or withdrawn(store, slug, agent):
            continue
        late = now_ms - max(marked, freed_at(store.redis, slug, agent.name))
        if late < LATE_MS:
            continue
        found.append(
            Finding(
                KIND,
                agent.name,
                f"{agent.name} still holds its seat {late // MINUTE_MS} minutes after its held handoff came due",
                (f"record state {agent.state}", f"seat {agent.seat}"),
                "two minutes past due",
                late // MINUTE_MS,
            )
        )
    return found


def _finish(store: RedisStore, slug: str, agent: AgentRecord, handed_at: int) -> AgentRecord:
    done = replace(agent, state="finished")
    store.put_agent(slug, done)  # pyright: ignore[reportUnknownMemberType]
    if agent.lane == MASTER:
        store.redis.delete(_key(store, slug, agent.name, HANDED))
        store.redis.set(_key(store, slug, agent.name, LEFT), handed_at, ex=idle.BEAT_TTL_S)
    exits.settle(InboxStore(store.redis), agent.name, agent.seat, HANDED_OFF)  # pyright: ignore[reportUnknownMemberType]
    return done
