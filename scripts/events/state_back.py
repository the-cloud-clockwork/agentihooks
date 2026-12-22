"""agentihooks state-copy --back: brings the fleet stores that went live on NATS back into Redis, before their switch is
turned off.

It counts and writes nothing without --apply, which needs the store on the switch list, and never writes NATS. A key
NATS alone holds is created. A key both hold differently takes the NATS value only when Redis holds a value NATS held
before, so a change made on Redis since is kept and reported. Counters and times take the higher side, checkpoints the
later row, operator words every row.
"""

import json
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from . import state
from .bus import StateConflict
from .redis_state import RedisStateStore
from .state_copy import NAMES, NatsTarget, Refused, Source, Unreadable, read_redis

INTERVAL = "metrics-interval"
CHECKPOINTS = "fleet-checkpoint"
ROUTING = "routing"
WORDS = "operator-words"
STORES = (INTERVAL, CHECKPOINTS, ROUTING, NAMES, WORDS)
COUNTER = "seq."


@dataclass
class Plan:
    writes: dict[str, bytes] = field(default_factory=dict[str, bytes])
    created: int = 0
    counters: int = 0
    kept: int = 0


def _parsed(value: bytes) -> Any:
    return json.loads(value) if value else None


def _higher(ours: dict[str, int], theirs: dict[str, int]) -> dict[str, int]:
    return {**ours, **{kind: max(count, ours.get(kind, 0)) for kind, count in theirs.items()}}


def _later(ours: dict[str, dict[str, Any]], theirs: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    newer = {
        name: row
        for name, row in theirs.items()
        if name not in ours or row["expires_at_ms"] > ours[name]["expires_at_ms"]
    }
    return {**ours, **newer}


def _joined(ours: list[Any], theirs: list[Any]) -> list[Any]:
    return [*ours, *(row for row in theirs if row not in ours)]


def merged(bucket: str, key: str, ours: bytes, theirs: bytes, past: Callable[[], list[bytes]]) -> bytes | None:
    """What Redis should hold for a key both stores hold; None when Redis holds a change NATS never had."""
    held, wanted = _parsed(ours), _parsed(theirs)
    if held == wanted:
        return ours
    if bucket == INTERVAL:
        found: Any = max(held, wanted)
    elif bucket == NAMES and key.startswith(COUNTER):
        found = _higher(held or {}, wanted or {})
    elif bucket == CHECKPOINTS:
        found = _later(held or {}, wanted or {})
    elif ours and ours in past():
        return theirs
    elif bucket == WORDS:
        found = _joined(held or [], wanted or [])
    else:
        return None
    return ours if found == held else json.dumps(found).encode()


def plan(bucket: str, source: Source, held: Mapping[str, bytes], past: Callable[[str], list[bytes]]) -> Plan:
    found = Plan()
    for key, theirs in held.items():
        ours = source.values.get(key)
        value = theirs if ours is None else merged(bucket, key, ours, theirs, lambda key=key: past(key))
        if value is None:
            found.kept += 1
        elif value != ours:
            found.writes[key] = value
            found.created += ours is None
            found.counters += bucket == NAMES and key.startswith(COUNTER)
    return found


def _write(redis: Any, bucket: str, source: Source, writes: Mapping[str, bytes]) -> int:
    """Write counters first, each key at the revision that still holds the value the plan was made from."""
    store, written = RedisStateStore(redis, bucket), 0
    for key in sorted(writes, key=lambda key: (not key.startswith(COUNTER), key)):
        entry = store.get(key)
        try:
            if entry is None:
                store.create(key, writes[key])
            elif entry.value == source.values.get(key):
                store.update(key, writes[key], entry.revision)
            else:
                continue
        except StateConflict:
            continue
        written += 1
    return written


def _line(bucket: str, source: Source, held: Mapping[str, bytes], found: Plan, written: int | None) -> str:
    done = f"wrote {written} of" if written is not None else "to write"
    return (
        f"{bucket}: nats keys {len(held)}, redis keys {len(source.values)}, {done} {len(found.writes)} keys "
        f"({found.created} new, {found.counters} counters), kept {found.kept} changed on Redis alone, "
        f"only on redis {len(source.values.keys() - held.keys())}"
    )


def back(bucket: str, redis: Any, target: NatsTarget, apply: bool) -> tuple[bool, str]:
    """Count one store, and with apply write it and count again; True when nothing is left to write or decide."""

    def past(key: str) -> list[bytes]:
        return target.past(bucket, key)

    source = read_redis(redis, bucket)
    if source.mapped:
        raise Refused(f"{bucket}: {source.mapped} keys have names NATS refuses, so the two sides cannot be compared")
    held = target.entries(bucket) or {}
    found = plan(bucket, source, held, past)
    if not apply:
        return True, _line(bucket, source, held, found, None)
    line = _line(bucket, source, held, found, _write(redis, bucket, source, found.writes))
    left = plan(bucket, read_redis(redis, bucket), target.entries(bucket) or {}, past)
    return not (left.writes or left.kept), f"{line}; left to write {len(left.writes)}"


def run(store: str, apply: bool, redis: Any, target: NatsTarget, environ: Mapping[str, str]) -> int:
    status = 0
    for bucket in STORES if store == "all" else (store,):
        try:
            if bucket not in STORES:
                raise Refused(f"{bucket}: only {', '.join(STORES)} are copied back")
            if apply and bucket not in state.bus_buckets(environ):
                raise Refused(f"{bucket}: {state.BUS_BUCKETS_ENV} does not list it, so Redis is its current copy")
            clean, line = back(bucket, redis, target, apply)
        except (Refused, Unreadable, ValueError) as refusal:
            print(f"state-copy: refused {refusal}", file=sys.stderr)
            status = 2
            continue
        print(line)
        status = max(status, int(not clean))
    return status
