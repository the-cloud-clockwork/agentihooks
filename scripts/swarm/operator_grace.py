"""The operator's 300 second grace: a live master keeps its seat and its pane while the operator talks to it.

The counter is ``idle.last_prompt``, which only words he typed restart; a swarm delivery, a cron, a wake or a task
notification never does. Past 300 seconds the master still stays until the turn his message started ends, unless its
session shows no tool call for the minutes after which the stall check calls a master stalled. Every path that would
end or replace a live master asks this module first; a dead one is replaced at once.
"""

from collections.abc import Callable, Container, Iterable
from dataclasses import replace
from typing import Any

from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.swarm import idle, typed_time
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmError

GRACE_MS = 300_000
GRACE_S = GRACE_MS // 1000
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
        return _talking(redis, slug, name, now_ms)
    except StoreError:
        return True


def _talking(redis: Any, slug: str, name: str, now_ms: int) -> bool:
    times = (idle.last_prompt(redis, slug, name), typed_time.last(slug, name))
    last = max((at for at in times if at is not None), default=None)
    return last is not None and talking(
        last, lambda: (idle.last_answer(redis, slug, name), idle.heartbeat(redis, slug, name)), now_ms
    )


def talking(last: int, turn: Callable[[], tuple[int | None, dict[str, Any] | None]], now_ms: int) -> bool:
    """The rule for the master of a ledger swarm and of a quick one: the operator typed at ``last`` inside the grace,
    or the turn his message started still runs. ``turn`` reads the end of the last answer and the last beat, and is
    asked only past the grace."""
    from scripts.swarm.health import findings

    if now_ms - last < GRACE_MS:
        return True
    answered, beat = turn()
    if beat is None or beat["state"] == idle.IDLE or (answered is not None and answered >= last):
        return False
    quiet: int = findings.limits().stalled_minutes  # pyright: ignore[reportUnknownMemberType]
    return now_ms - beat["at"] < quiet * findings.MINUTE_MS


def keeps(store: RedisStore, slug: str, agent: AgentRecord, live: bool, now_ms: int) -> bool:
    """Whether ``agent`` is a live master the operator still talks to."""
    return live and agent.lane == MASTER and held(store.redis, slug, agent.name, now_ms)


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
        if agent.state == "finished" and keeps(store, slug, agent, agent.name in live, now_ms)
    }


def refuse(store: RedisStore, slug: str, agents: Iterable[AgentRecord], live: Container[str], now_ms: int) -> None:
    """Refuse a command that would end one of ``agents`` while the operator talks to it."""
    if names := staying(store, slug, agents, live, now_ms):
        raise SwarmError(STAYS.format(name=names[0]))


def _key(store: RedisStore, slug: str, name: str) -> str:
    return store.key(slug, "operator-grace-handoff", name)


def hand_off(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> None:
    """End ``agent`` after its accepted handoff, or mark that handoff for ``due`` while the operator talks to it."""
    if keeps(store, slug, agent, True, now_ms):
        store.redis.set(_key(store, slug, agent.name), now_ms)
    else:
        _finish(store, slug, agent)


def answer(store: RedisStore, slug: str, agent: AgentRecord) -> tuple[str, str]:
    """The state and the next step the handoff command prints."""
    return HELD if _marked(store, slug, agent) else ENDED


def _marked(store: RedisStore, slug: str, agent: AgentRecord) -> bool:
    return agent.lane == MASTER and store.redis.get(_key(store, slug, agent.name)) is not None


def due(store: RedisStore, slug: str, agent: AgentRecord, live: bool, now_ms: int) -> AgentRecord:
    """``agent``, finished when it is a master whose marked handoff nothing holds any longer."""
    if agent.state == "finished" or not _marked(store, slug, agent) or keeps(store, slug, agent, live, now_ms):
        return agent
    return _finish(store, slug, agent)


def _finish(store: RedisStore, slug: str, agent: AgentRecord) -> AgentRecord:
    done = replace(agent, state="finished")
    store.put_agent(slug, done)  # pyright: ignore[reportUnknownMemberType]
    if agent.lane == MASTER:
        store.redis.delete(_key(store, slug, agent.name))
    exits.settle(InboxStore(store.redis), agent.name, agent.seat, "handed off its seat")  # pyright: ignore[reportUnknownMemberType]
    return done
