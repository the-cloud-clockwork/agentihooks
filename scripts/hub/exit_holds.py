"""Each hub lifecycle decision that holds a hive agent exit, kept in swarm Redis per exit with the check that held it,
when the hold began and when it released, so a held exit stays explained after the hive reports are rewritten and the
controller pod is replaced."""

import json
import time
from typing import Any

from redis.exceptions import WatchError

from scripts.swarm.store import AgentRecord

KEY = "exit-holds"
ROWS = 100
ATTEMPTS = 5
DAY_MS = 24 * 60 * 60_000
MINUTE_MS = 60_000
CLOCK = "%H:%M"
OPEN = "exit held  {agent}  task {task}  hive {hive}  {check}  since {began} UTC  {minutes} minutes"
RELEASED = "exit hold released  {agent}  task {task}  hive {hive}  {check}  {began} to {released} UTC"


def note(store: Any, slug: str, agent: AgentRecord, check: str, now_ms: int) -> None:
    """Keep the decision for ``agent``'s exit: ``check`` names what holds it, empty when nothing does.

    The same check as the open hold writes nothing, another check releases the open hold and opens its own, and a
    decision that no longer holds releases the open hold once. The read and the write are one transaction on the
    swarm's hash, read again when another hub writes it between them, at most ATTEMPTS times.
    """
    key, field = store.key(slug, KEY), f"{agent.execution_id}:{agent.generation}"
    with store.redis.pipeline() as pipe:
        for attempt in range(ATTEMPTS):
            try:
                if _written(pipe, key, field, agent, check, now_ms):
                    _trim(store, key)
                return
            except WatchError:
                if attempt + 1 == ATTEMPTS:
                    raise


def _written(pipe: Any, key: str, field: str, agent: AgentRecord, check: str, now_ms: int) -> bool:
    """Apply the decision to the exit's record while ``key`` is watched, False when it changes nothing."""
    pipe.watch(key)
    raw = pipe.hget(key, field)
    record: dict[str, Any] = json.loads(raw) if raw else _record(agent)
    holds: list[dict[str, Any]] = record["holds"]
    current = holds[-1] if holds and holds[-1]["released_at"] is None else None
    if (current["check"] if current else "") == check:
        return False
    if current:
        current["released_at"] = now_ms
    if check:
        holds.append({"check": check, "began_at": now_ms, "released_at": None})
    pipe.multi()
    pipe.hset(key, field, json.dumps(record))
    pipe.execute()
    return True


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


def _trim(store: Any, key: str) -> None:
    """Drop the exits whose latest hold released longest ago while more than ROWS exits are kept."""
    kept = {field: json.loads(raw) for field, raw in store.redis.hgetall(key).items()}
    released = sorted(
        (record["holds"][-1]["released_at"], field)
        for field, record in kept.items()
        if record["holds"][-1]["released_at"] is not None
    )
    stale = [field for _, field in released[: max(len(kept) - ROWS, 0)]]
    if stale:
        store.redis.hdel(key, *stale)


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
