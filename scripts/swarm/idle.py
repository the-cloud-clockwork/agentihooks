"""Whether the tick may count a swarm agent idle: its herdr pane, its session heartbeat and any wait it declared.

Hooks record the heartbeat (working on prompts and tool calls, idle at Stop); `agentihooks swarm <id> wait` records
the wait. The agent is idle only when the pane reads idle, the heartbeat does not say working and no wait holds.
"""

import json
from typing import Any, TypedDict

from scripts.swarm import agent_reads
from scripts.swarm.delivery import READY
from scripts.swarm.store import PREFIX, SwarmError

WORKING, WAITING, IDLE = "working", "waiting", "idle"
STALE_MS = 20 * 60_000
BEAT_TTL_S = 24 * 3600
WORD_TTL_S = 30 * BEAT_TTL_S
Word = tuple[int, str]
Resolved = dict[str, tuple[str, str]]
NO_WORD: Word = (0, "")
KEEP, HANDOFF = "keep", "handoff"
REFUSED_TTL_S = 300
REFUSED_FRESH_MS = 90_000


class RefusedLogin(TypedDict):
    """A session on a refused master login ``slot``: whether it shows the dead login line, so it answers nobody, the
    words of the operator that wait in its pane, and when its hive saw it."""

    slot: int
    silent: bool
    words: list[str]
    at: int


def key(slug: str, kind: str, name: str, prefix: str = PREFIX) -> str:
    return ":".join((prefix, slug, kind, name))


def _resolved(redis: Any, slug: str, name: str) -> tuple[str, str]:
    from scripts.hive import scope
    from scripts.swarm import timing
    from scripts.swarm.naming import NameRegistry

    if found := agent_reads.resolution(redis, slug, name):
        return found
    name = timing.timed(NameRegistry(redis).resolve, name)
    return name, timing.timed(scope.readings, redis, slug, name)


def beat(redis, slug, name, state, at):
    name, prefix = _resolved(redis, slug, name)
    redis.set(key(slug, "heartbeat", name, prefix), json.dumps({"state": state, "at": at}), ex=BEAT_TTL_S)


def heartbeat(redis: Any, slug: str, name: str) -> dict[str, Any] | None:
    name, prefix = _resolved(redis, slug, name)
    raw = agent_reads.get(redis, key(slug, "heartbeat", name, prefix))
    return json.loads(raw) if raw else None


def prompted(redis, slug, name, at):
    name, prefix = _resolved(redis, slug, name)
    redis.set(key(slug, "prompt", name, prefix), at, ex=BEAT_TTL_S)


def last_prompt(redis: Any, slug: str, name: str) -> int | None:
    name, prefix = _resolved(redis, slug, name)
    raw = agent_reads.get(redis, key(slug, "prompt", name, prefix))
    return int(raw) if raw else None


def answered(redis: Any, slug: str, name: str, at: int) -> None:
    name, prefix = _resolved(redis, slug, name)
    redis.set(key(slug, "answered", name, prefix), at, ex=BEAT_TTL_S)


def last_answer(redis: Any, slug: str, name: str) -> int | None:
    name, prefix = _resolved(redis, slug, name)
    raw = redis.get(key(slug, "answered", name, prefix))
    return int(raw) if raw else None


def wrote(redis: Any, slug: str, name: str, at: int) -> None:
    """Record when text he has not sent was last seen in the input line of ``name``."""
    name, prefix = _resolved(redis, slug, name)
    redis.set(key(slug, "unsent", name, prefix), at, ex=BEAT_TTL_S)


def last_unsent(redis: Any, slug: str, name: str) -> int | None:
    name, prefix = _resolved(redis, slug, name)
    raw = redis.get(key(slug, "unsent", name, prefix))
    return int(raw) if raw else None


def refuse_login(redis: Any, slug: str, name: str, found: RefusedLogin) -> None:
    """Record that ``name`` runs on a login the service refused while another stored login answers."""
    name, prefix = _resolved(redis, slug, name)
    redis.set(key(slug, "refused-login", name, prefix), json.dumps(found), ex=REFUSED_TTL_S)


def refused_login(redis: Any, slug: str, name: str, now_ms: int) -> RefusedLogin | None:
    """What the hive of ``name`` last said of its refused login; None once that hive said nothing for 90 seconds, as
    after a new sign in."""
    name, prefix = _resolved(redis, slug, name)
    raw = redis.get(key(slug, "refused-login", name, prefix))
    found: RefusedLogin | None = json.loads(raw) if raw else None
    return found if found and now_ms - found["at"] < REFUSED_FRESH_MS else None


def said(text: str | None) -> Word:
    """A kept word as its time and what it was; no word when there is none or it cannot be read."""
    at, _, word = (text or "").partition(" ")
    return (int(at), word) if at.isdigit() else NO_WORD


def order(redis: Any, slug: str, name: str, word: Word) -> None:
    name, prefix = _resolved(redis, slug, name)
    redis.set(key(slug, "word", name, prefix), f"{word[0]} {word[1]}", ex=WORD_TTL_S)


def last_order(redis: Any, slug: str, name: str) -> Word:
    name, prefix = _resolved(redis, slug, name)
    return said(redis.get(key(slug, "word", name, prefix)))


def begin_turn(redis: Any, slug: str, name: str, at: int = 0) -> None:
    name, prefix = _resolved(redis, slug, name)
    redis.incr(key(slug, "turn", name, prefix))
    redis.set(key(slug, "turn-at", name, prefix), at, ex=BEAT_TTL_S)


def past_first_prompt(redis: Any, slug: str, name: str) -> bool:
    """False while name's session has only its first prompt, with no tool call after it."""
    beat = heartbeat(redis, slug, name) or {}
    name, prefix = _resolved(redis, slug, name)
    count = int(redis.get(key(slug, "turn", name, prefix)) or 0)
    began = int(redis.get(key(slug, "turn-at", name, prefix)) or 0)
    return count > 1 or beat.get("at", 0) > began


def turn(redis, slug, name):
    name, prefix = _resolved(redis, slug, name)
    return redis.get(key(slug, "turn", name, prefix))


def remember_wait(redis, slug: str, name: str, entry: dict, end: int, prefix: str) -> None:
    ended = {**entry, "until": min(entry["until"], end)}
    redis.hset(key(slug, "wait-history", name, prefix), str(entry["at"]), json.dumps(ended))


def wait_history(redis: Any, slug: str, name: str) -> list[dict[str, Any]]:
    return history(stored_waits(redis, slug, {name: _resolved(redis, slug, name)})[name])


def history(stored: dict[str, str]) -> list[dict[str, Any]]:
    """The waits ``stored_waits`` read of one agent, in the order they began."""
    return sorted((json.loads(raw) for raw in stored.values()), key=lambda held: held["at"])


def stored_waits(redis: Any, slug: str, resolved: Resolved) -> dict[str, dict[str, str]]:
    """Every wait each agent of ``resolved`` declared, as stored, by when it began, under each of its aliases and on
    every hive; the aliases and the waits are read in one call each."""
    from scripts.hive import scope
    from scripts.swarm.naming import NameRegistry

    if not resolved:
        return {}
    aliases = NameRegistry(redis).aliases_each(list(dict.fromkeys(current for current, _ in resolved.values())))
    hives = [f"{scope.root(hive)}:swarm" for hive in scope.joined(redis)]
    keys = [
        (name, key(slug, "wait-history", candidate, source))
        for name, (current, prefix) in resolved.items()
        for candidate in (*aliases[current], current)
        for source in dict.fromkeys((PREFIX, prefix, *hives))
    ]
    with redis.pipeline(transaction=False) as pipe:
        for _, one in keys:
            pipe.hgetall(one)
        found: list[dict[str, str]] = pipe.execute()
    stored: dict[str, dict[str, str]] = {name: {} for name in resolved}
    for (name, _), held in zip(keys, found, strict=True):
        stored[name].update(held)
    return stored


def declare_wait(redis: Any, slug: str, name: str, until: int, reason: str, at: int, on: Any = None) -> None:
    name, prefix = _resolved(redis, slug, name)
    if until <= at:
        raise SwarmError("a wait needs an end time in the future")
    entry = {"until": until, "reason": reason, "at": at, **({"on": on} if on else {})}
    active = key(slug, "wait", name, prefix)

    def update(pipe):
        previous = pipe.get(active)
        pipe.multi()
        if previous:
            remember_wait(pipe, slug, name, json.loads(previous), at, prefix)
        remember_wait(pipe, slug, name, entry, until, prefix)
        pipe.set(active, json.dumps(entry), px=until - at)
        if named(entry):
            pipe.set(key(slug, "waited", name, prefix), until, px=until - at + BEAT_TTL_S * 1000)

    redis.transaction(update, active)
    if named(entry):
        from scripts.gates import quiet

        quiet.lift(redis, slug, name)


def named(entry):
    return bool(entry.get("on") or entry.get("reason", "").strip())


def wait(redis: Any, slug: str, name: str) -> dict[str, Any] | None:
    name, prefix = _resolved(redis, slug, name)
    raw = agent_reads.get(redis, key(slug, "wait", name, prefix))
    return json.loads(raw) if raw else None


def _raws(
    redis: Any, slug: str, kind: str, names: list[str], resolved: Resolved | None = None
) -> dict[str, str | None]:
    """The stored ``kind`` value of each of ``names``, read in one call, with their current names and hosts read in one
    call each unless ``resolved`` holds them."""
    if not names:
        return {}
    known = resolved or agent_reads.resolutions(redis, slug, names)
    raws = redis.mget([key(slug, kind, *known[name]) for name in names])
    return dict(zip(names, raws, strict=True))


def waits(
    redis: Any, slug: str, names: list[str], resolved: Resolved | None = None
) -> dict[str, dict[str, Any] | None]:
    """``wait`` of each of ``names``, with their current names, hosts and waits read in one call each."""
    return {name: json.loads(raw) if raw else None for name, raw in _raws(redis, slug, "wait", names, resolved).items()}


def heartbeats(redis: Any, slug: str, names: list[str]) -> dict[str, dict[str, Any] | None]:
    """``heartbeat`` of each of ``names``, read together as ``waits`` reads waits."""
    return {name: json.loads(raw) if raw else None for name, raw in _raws(redis, slug, "heartbeat", names).items()}


def last_prompts(redis: Any, slug: str, names: list[str]) -> dict[str, int | None]:
    """``last_prompt`` of each of ``names``, read together as ``waits`` reads waits."""
    return {name: int(raw) if raw else None for name, raw in _raws(redis, slug, "prompt", names).items()}


def waited(redis: Any, slug: str, name: str) -> int:
    return waited_each(redis, slug, [name])[name]


def waited_each(redis: Any, slug: str, names: list[str]) -> dict[str, int]:
    """When the last wait of each of ``names`` ended, 0 for none, read together as ``waits`` reads waits."""
    return {name: int(raw) if raw else 0 for name, raw in _raws(redis, slug, "waited", names).items()}


def woke(redis, slug, name):
    name, prefix = _resolved(redis, slug, name)
    raw = redis.get(key(slug, "woke", name, prefix))
    return int(raw) if raw else 0


def end_wait(redis, slug, name, at):
    name, prefix = _resolved(redis, slug, name)
    active = key(slug, "wait", name, prefix)

    def update(pipe):
        previous = pipe.get(active)
        pipe.multi()
        if previous:
            remember_wait(pipe, slug, name, json.loads(previous), at, prefix)
        pipe.delete(active)
        pipe.set(key(slug, "waited", name, prefix), at, ex=BEAT_TTL_S)

    redis.transaction(update, active)


def verdict(pane: str, heartbeat: dict[str, Any] | None, wait: dict[str, Any] | None, now_ms: int) -> str:
    if pane == "dead":
        return "dead"
    if pane == WAITING:
        return WAITING
    if pane not in READY:
        return WORKING
    if heartbeat and heartbeat.get("state") == WORKING and now_ms - heartbeat.get("at", 0) < STALE_MS:
        return WORKING
    if wait and wait.get("until", 0) > now_ms:
        return WAITING
    return IDLE


def working(redis: Any, slug: str, name: str, now_ms: int) -> bool:
    """True while name's heartbeat alone says it works: the rule by which the tick and the hub keep an agent that
    failed its launch check."""
    return verdict(IDLE, heartbeat(redis, slug, name), None, now_ms) == WORKING


def of(store, runtime, slug, agent, now_ms):
    found = (heartbeat(store.redis, slug, agent.name), wait(store.redis, slug, agent.name))
    return verdict(runtime.status(agent), *found, now_ms)
