"""Each hub lifecycle decision that holds a hive agent exit, kept in swarm Redis per exit with the check that held it,
when the hold began and when it released, so a held exit stays explained after the hive reports are rewritten and the
controller pod is replaced."""

import json
import time
from typing import Any

from scripts.swarm.store import AgentRecord

KEY = "exit-holds"
ROWS = 100
DAY_MS = 24 * 60 * 60_000
MINUTE_MS = 60_000
CLOCK = "%H:%M"
OPEN = "exit held  {agent}  task {task}  hive {hive}  {check}  since {began} UTC  {minutes} minutes"
RELEASED = "exit hold released  {agent}  task {task}  hive {hive}  {check}  {began} to {released} UTC"


def note(store: Any, slug: str, agent: AgentRecord, check: str, now_ms: int) -> None:
    """Keep the decision for ``agent``'s exit: ``check`` names what holds it, empty when nothing does.

    The same check as the open hold writes nothing, another check releases the open hold and opens its own, and a
    decision that no longer holds releases the open hold once. A hold opens only for an agent ``slug`` still lists,
    and no release ends before its hold began. The read, the write and the trim are one transaction on the swarm's
    hash, read again whenever another hub writes it between them; each retry follows a write another hub committed,
    so the loop ends.
    """
    from redis.exceptions import WatchError

    with store.redis.pipeline() as pipe:
        while True:
            try:
                _write(pipe, store, slug, agent, check, now_ms)
                return
            except WatchError:
                continue


def _write(pipe: Any, store: Any, slug: str, agent: AgentRecord, check: str, now_ms: int) -> None:
    """Apply the decision to the exit's record while its hash is watched, dropping the exits past the cap with it; the
    listed agents are read after the record, so a hold opens only for an agent the swarm listed then."""
    key, field = store.key(slug, KEY), f"{agent.execution_id}:{agent.generation}"
    pipe.watch(key)
    raw = pipe.hget(key, field)
    record: dict[str, Any] = json.loads(raw) if raw else _record(agent)
    holds: list[dict[str, Any]] = record["holds"]
    current = holds[-1] if holds and holds[-1]["released_at"] is None else None
    if (current["check"] if current else "") == check:
        return
    opens = bool(check) and agent.name in store.listed(slug)
    if not (current or opens):
        return
    if current:
        _end(current, now_ms)
    if opens:
        holds.append({"check": check, "began_at": now_ms, "released_at": None})
    kept = {name: json.loads(value) for name, value in pipe.hgetall(key).items()}
    stale = _stale({**kept, field: record}, field)
    pipe.multi()
    pipe.hset(key, field, json.dumps(record))
    if stale:
        pipe.hdel(key, *stale)
    pipe.execute()


def release_dropped(store: Any, slug: str, now_ms: int) -> None:
    """Release at ``now_ms``, or when it began if later, every open hold whose agent ``slug`` no longer lists: a
    decision another hub noted after the exit settled and the agent was dropped, which no later lifecycle decision
    reaches.

    The read, the release and the write are one transaction on the swarm's hash, read again whenever another hub
    writes it between them.
    """
    from redis.exceptions import WatchError

    with store.redis.pipeline() as pipe:
        while True:
            try:
                _release(pipe, store, slug, now_ms)
                return
            except WatchError:
                continue


def _release(pipe: Any, store: Any, slug: str, now_ms: int) -> None:
    """Release the open holds of the agents ``slug`` no longer lists while the swarm's hash is watched; the listed
    agents are read after the hash, so a hold read there belongs to an agent the swarm listed before."""
    key = store.key(slug, KEY)
    pipe.watch(key)
    kept = {name: json.loads(value) for name, value in pipe.hgetall(key).items()}
    listed = store.listed(slug)
    gone = {
        name: record
        for name, record in kept.items()
        if record["agent"] not in listed and record["holds"][-1]["released_at"] is None
    }
    if not gone:
        return
    for record in gone.values():
        _end(record["holds"][-1], now_ms)
    pipe.multi()
    pipe.hset(key, mapping={name: json.dumps(record) for name, record in gone.items()})
    pipe.execute()


def _end(hold: dict[str, Any], now_ms: int) -> None:
    """Release ``hold`` at ``now_ms``, or when it began if another hub's clock began it later."""
    hold["released_at"] = max(now_ms, hold["began_at"])


def records(store: Any, slug: str) -> list[dict[str, Any]]:
    """Every kept exit record of ``slug``, ordered by when its first hold began."""
    kept = [json.loads(raw) for raw in store.redis.hgetall(store.key(slug, KEY)).values()]
    return sorted(kept, key=lambda record: record["holds"][0]["began_at"])


def status_lines(store: Any, slug: str, now_ms: int) -> list[str]:
    """One swarm status line per open hold and per hold released within the day, ordered by when it began."""
    spans = [(record, hold) for record in records(store, slug) for hold in record["holds"]]
    shown = [
        (record, hold) for record, hold in spans if hold["released_at"] is None or now_ms - hold["released_at"] < DAY_MS
    ]
    return [_line(record, hold, now_ms) for record, hold in sorted(shown, key=lambda pair: pair[1]["began_at"])]


def _record(agent: AgentRecord) -> dict[str, Any]:
    """A new exit record for ``agent`` with no hold yet."""
    return {
        "agent": agent.name,
        "task": agent.task,
        "hive": agent.hive,
        "execution": agent.execution_id,
        "generation": agent.generation,
        "holds": [],
    }


def _stale(kept: dict[str, dict[str, Any]], written: str) -> list[str]:
    """The exits other than ``written`` whose latest hold released longest ago while more than ROWS exits are kept."""
    released = sorted(
        (record["holds"][-1]["released_at"], name)
        for name, record in kept.items()
        if name != written and record["holds"][-1]["released_at"] is not None
    )
    return [name for _, name in released[: max(len(kept) - ROWS, 0)]]


def _line(record: dict[str, Any], hold: dict[str, Any], now_ms: int) -> str:
    """The status line of one hold of an exit record."""
    named = {"agent": record["agent"], "task": record["task"], "hive": record["hive"], "check": hold["check"]}
    if hold["released_at"] is None:
        minutes = (now_ms - hold["began_at"]) // MINUTE_MS
        return OPEN.format(**named, began=_clock(hold["began_at"]), minutes=minutes)
    return RELEASED.format(**named, began=_clock(hold["began_at"]), released=_clock(hold["released_at"]))


def _clock(at_ms: int) -> str:
    """The UTC hour and minute of ``at_ms``."""
    return time.strftime(CLOCK, time.gmtime(at_ms / 1000))
