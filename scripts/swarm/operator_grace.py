"""The operator's grace: a live master keeps its seat and its pane while the operator talks to it.

It stays while his last message waits for its answer, unless its session shows no tool call for the minutes after which
the stall check calls a master stalled, and 300 seconds from that answer, with Remote Control too. After his handoff word
the 300 seconds count from that word. Only words he typed count, and the answer is the end of the first turn after them:
a swarm delivery, a cron, a wake or a task notification makes nothing longer. Every path that would end or replace a live
master asks this module first; a dead one is replaced at once.

Text he wrote and has not sent holds the master as long as it stands in the input line, and 300 seconds more. It is read
on the master's machine; a tick elsewhere counts from the time the hive there sent to the store.

His last word wins between keep going and a handoff: keep going takes back a handoff accepted before it, his handoff
word after it makes the same handoff count again.
"""

import time
from collections.abc import Callable, Container, Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.swarm import idle, typed_time
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmError

if TYPE_CHECKING:
    from scripts.swarm.health.findings import Finding

# Important operator order. Do not change. 5 mins, only one value for everything, Remote Control too.
GRACE_MS = 300_000
GRACE_S = GRACE_MS // 1000
LATE_MS = 120_000
KIND = "held handoff"
HANDED_OFF = "handed off its seat"
HANDED, LEFT = "operator-grace-handoff", "operator-grace-left"
REASON, COMPACTED = "operator-grace-reason", "operator-grace-compacted"
RECYCLE_REASON = "recycle"
TALKING = "the operator talks to it: his message waits for its answer, or he had no time yet to read that answer"
STAYS = "{name} stays in its seat: " + TALKING + "; try again later"
ENDED = ("handoff", "stop now; a successor continues from your document")
HELD = (
    "handoff-held",
    "continue as master and answer the operator; your handoff is accepted and completes itself once he has been quiet "
    f"{GRACE_S} seconds after your answer, with no second handoff command",
)


def held(redis: Any, slug: str, name: str, now_ms: int) -> bool:
    """Whether the operator typed to ``name`` inside the grace, or the answer to his last message is still running.
    The newer of the store's time and the one kept on this machine counts; a store that cannot be read holds. A session
    on a refused login that shows so answers him no more, so nothing holds it."""
    from scripts.storage.errors import StoreError

    try:
        if now_ms >= freed_at(redis, slug, name):
            return False
        dead = idle.refused_login(redis, slug, name, now_ms)
        return dead is None or not dead["silent"]
    except StoreError:
        return True


def talks(slug: str, name: str, redis: Any = None) -> bool:
    """``held`` now, asked on the master's own machine: with no store to read, the times kept there decide."""
    from scripts.swarm import store

    now_ms = time.time_ns() // 1_000_000
    try:
        redis = store.connect().redis if redis is None else redis
    except SwarmError:
        last, silent = typed_time.last(slug, name), {"state": idle.IDLE, "at": 0}
        if now_ms < unsent_until(typed_time.last_unsent(slug, name)):
            return True
        return last is not None and now_ms < _kept_here(slug, name, last, silent)
    return held(redis, slug, name, now_ms)


def freed_at(redis: Any, slug: str, name: str) -> int:
    """When his last message and the text he has not sent stop holding ``name``; 0 when he never typed to it."""
    written = unsent_until(idle.last_unsent(redis, slug, name), typed_time.last_unsent(slug, name))
    times = (idle.last_prompt(redis, slug, name), typed_time.last(slug, name))
    last = max((at for at in times if at is not None), default=None)
    if last is None:
        return written
    answered, beat = idle.last_answer(redis, slug, name), idle.heartbeat(redis, slug, name)
    return max(written, released_at(last, answered, beat, _last_word(redis, slug, name)))


def _kept_here(slug: str, name: str, last: int, beat: dict[str, Any]) -> int:
    """``released_at`` of a message typed at ``last``, from what this machine kept alone."""
    return released_at(last, typed_time.answered(slug, name), beat, typed_time.last_word(slug, name))


def _last_word(redis: Any, slug: str, name: str) -> idle.Word:
    return max(idle.last_order(redis, slug, name), typed_time.last_word(slug, name))


def unsent_until(*seen: int | None) -> int:
    """When text he has not sent stops holding a master: 300 seconds after it last stood in the input line, so they
    start again when it goes away; 0 when none was seen."""
    return max((at + GRACE_MS for at in seen if at is not None), default=0)


def released_at(
    last: int,
    answered: int | None,
    beat: dict[str, Any] | None,
    word: idle.Word = idle.NO_WORD,
) -> int:
    """The rule for the master of a ledger swarm and of a quick one. A message typed at ``last`` holds it until its
    answer ended or its session hung, and 300 seconds from the answer. When it was his handoff word, the 300 seconds
    count from it and the answer adds none."""
    from scripts.swarm.health import findings as health

    quiet = 0 if word[1] == idle.HANDOFF and word[0] >= last else GRACE_MS
    if answered is not None and answered >= last:
        ended = answered + quiet
    elif beat is None or (beat["state"] == idle.IDLE and beat["at"] >= last):
        ended = last + quiet
    else:
        stalled: int = health.limits().stalled_minutes  # pyright: ignore[reportUnknownMemberType]
        ended = (last if beat["state"] == idle.IDLE else beat["at"]) + stalled * health.MINUTE_MS
    return max(last + GRACE_MS, ended)


def let_go_at(kept: Callable[[str], str], now_ms: int) -> int:
    """``released_at`` of his last message for a master whose hooks keep each moment as a text ``kept`` reads."""

    def at(moment: str) -> int | None:
        return idle.said(kept(moment))[0] or None

    typed, worked = at("typed") or 0, {"state": idle.WORKING, "at": now_ms}
    return released_at(typed, at("answered"), worked, idle.said(kept("word")))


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
    at, word = _last_word(redis, slug, name)
    return at if word == idle.KEEP else 0


def withdraws(kept_at: int, handed_at: int | None) -> bool:
    """Whether a keep going typed at ``kept_at`` takes back the handoff accepted at ``handed_at``."""
    return handed_at is not None and kept_at >= handed_at


def withdrawn(store: RedisStore, slug: str, agent: AgentRecord) -> bool:
    """Whether his keep going, or the confirmed compaction of the session's own conversation after a handoff asked
    for the context limit, took back the handoff of ``agent``, until his handoff word makes it count again. His last
    word wins: a compaction withdraws nothing once his last word is a handoff order, whatever reason the command
    carried. One that already finished its record is taken back only while no successor sits."""
    handed = _handed_at(store, slug, agent)
    if handed is None:
        return False
    word = _last_word(store.redis, slug, agent.name)[1]
    by_word = withdraws(lifted_at(store.redis, slug, agent.name), handed)
    by_compaction = (
        word != idle.HANDOFF
        and _reason_at(store, slug, agent) == RECYCLE_REASON
        and withdraws(_compacted_at(store, slug, agent), handed)
    )
    if not (by_word or by_compaction):
        return False
    listed: list[AgentRecord] = store.agents(slug) if agent.state == "finished" else []  # pyright: ignore[reportUnknownMemberType]
    return not any(one.seat == agent.seat and one.name != agent.name and one.state != "finished" for one in listed)


def _key(store: RedisStore, slug: str, name: str, kind: str) -> str:
    return store.key(slug, kind, name)


def _at(store: RedisStore, slug: str, agent: AgentRecord, kind: str) -> int | None:
    raw = store.redis.get(_key(store, slug, agent.name, kind)) if agent.lane == MASTER else None
    return int(raw) if raw else None


def _handed_at(store: RedisStore, slug: str, agent: AgentRecord) -> int | None:
    """When the handoff of ``agent`` was accepted. A finished record with only the held mark is one an older copy
    wrote over a master his keep going had brought back."""
    left = _at(store, slug, agent, LEFT) if agent.state == "finished" else None
    return _at(store, slug, agent, HANDED) if left is None else left


def _reason_at(store: RedisStore, slug: str, agent: AgentRecord) -> str:
    """The reason given for the handoff ``agent`` holds, or an empty string when none was kept."""
    raw = store.redis.get(_key(store, slug, agent.name, REASON)) if agent.lane == MASTER else None
    return raw or ""


def _compacted_at(store: RedisStore, slug: str, agent: AgentRecord) -> int:
    """When ``agent``'s own session was last confirmed compacted, 0 when never noted."""
    return _at(store, slug, agent, COMPACTED) or 0


def hand_off(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int, reason: str = "") -> None:
    """End ``agent`` after its accepted handoff, or mark that handoff for ``due`` while the operator talks to it,
    with the reason it was asked for: only a handoff held for ``RECYCLE_REASON`` is ever withdrawn by a compaction."""
    if keeps(store, slug, agent, True, now_ms):
        store.redis.set(_key(store, slug, agent.name, HANDED), now_ms)
        if reason:
            store.redis.set(_key(store, slug, agent.name, REASON), reason)
    else:
        _finish(store, slug, agent, now_ms)
    if agent.lane == MASTER:
        typed_time.keep_handed(slug, agent.name, now_ms)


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
    return now_ms < _kept_here(slug, name, typed, {"state": idle.WORKING, "at": now_ms})


def note_compaction(slug: str, name: str, at_ms: int) -> str | None:
    """Withdraw, by code, a held handoff of ``name`` that was asked for the context limit, now its own session was
    really compacted: its limit counts again from this session's new size. None when the store cannot be reached,
    ``name`` holds no handoff, or the one it holds was not asked for the context limit; a compaction never withdraws
    a handoff the operator ordered himself, nor one asked for quota or the retirement of a seat. His last word wins:
    once it is a handoff order, whatever reason the command carried, nothing here withdraws it."""
    from scripts.swarm import store as store_module

    try:
        store = store_module.connect()
        agent = next((one for one in store.agents(slug) if one.name == name and one.lane == MASTER), None)  # pyright: ignore[reportUnknownMemberType]
    except SwarmError:
        return None
    if agent is None:
        return None
    handed = _handed_at(store, slug, agent)
    if handed is None or _reason_at(store, slug, agent) != RECYCLE_REASON:
        return None
    if _last_word(store.redis, slug, agent.name)[1] == idle.HANDOFF:
        return None
    store.redis.set(_key(store, slug, agent.name, COMPACTED), at_ms)
    if agent.state == "finished":
        _open_seat(store, slug, agent, at_ms)
    return (
        "the handoff asked for the context limit is withdrawn: you stay as master, and the limit counts again "
        "from this session's new size"
    )


def due(store: RedisStore, slug: str, agent: AgentRecord, live: bool, now_ms: int) -> AgentRecord:
    """``agent``, finished when it is a master whose marked handoff nothing holds or took back any longer."""
    if agent.state == "finished":
        return _open_seat(store, slug, agent, now_ms) if live else agent
    marked = _at(store, slug, agent, HANDED)
    if marked is None or keeps(store, slug, agent, live, now_ms) or (live and withdrawn(store, slug, agent)):
        return agent
    return _finish(store, slug, agent, marked)


def take_back(store: RedisStore, slug: str, name: str, now_ms: int) -> None:
    """Bring ``name`` back the moment he types keep going, when its accepted handoff had already finished its record."""
    listed: list[AgentRecord] = store.agents(slug)  # pyright: ignore[reportUnknownMemberType]
    for agent in listed:
        if agent.name == name and agent.lane == MASTER and agent.state == "finished":
            _open_seat(store, slug, agent, now_ms)


def _open_seat(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> AgentRecord:
    """Make a finished master his keep going took back a working one again, with its seat and its mail, so no reader
    of the record takes its seat for empty. Its handoff is held again, and his handoff word completes it. A record
    with no execution stays finished, and so does one whose finished successor still heads the seat, until the tick
    has archived that one; ``sits`` holds the seat of both."""
    if not withdrawn(store, slug, agent):
        return agent
    head = store.execution_occupants(slug).get(agent.seat)
    if head is not None and head.execution_id != agent.execution_id:
        return agent
    if store.seats.left(store.seats.occupants([agent.seat])[agent.seat].occupant, agent.seat):
        store.seats.occupy(agent.seat, agent.name, now_ms)
    held_key, left_key = (_key(store, slug, agent.name, kind) for kind in (HANDED, LEFT))
    store.redis.set(held_key, _handed_at(store, slug, agent) or now_ms)
    store.revive_agent(slug, replace(agent, state="working"), taken_back=True)
    listed: list[AgentRecord] = store.agents(slug)  # pyright: ignore[reportUnknownMemberType]
    back = next((one for one in listed if one.name == agent.name), agent)
    store.redis.delete(held_key if back.state == "finished" else left_key)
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


def end(store: RedisStore, slug: str, agent: AgentRecord) -> None:
    """Finish ``agent`` for another reason than its handoff, so no keep going he typed before brings it back. Only a
    master has handoff marks, and a worker hive may not write them."""
    if agent.lane == MASTER:
        store.redis.delete(*(_key(store, slug, agent.name, kind) for kind in (HANDED, LEFT)))
    store.put_agent(slug, replace(agent, state="finished"))  # pyright: ignore[reportUnknownMemberType]


def _finish(store: RedisStore, slug: str, agent: AgentRecord, handed_at: int) -> AgentRecord:
    done = replace(agent, state="finished")
    store.put_agent(slug, done)  # pyright: ignore[reportUnknownMemberType]
    if agent.lane == MASTER:
        store.redis.delete(_key(store, slug, agent.name, HANDED))
        store.redis.set(_key(store, slug, agent.name, LEFT), handed_at, ex=idle.BEAT_TTL_S)
    exits.settle(InboxStore(store.redis), agent.name, agent.seat, HANDED_OFF)  # pyright: ignore[reportUnknownMemberType]
    return done
