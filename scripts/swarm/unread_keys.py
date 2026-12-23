"""agentihooks unread-keys: counts the Redis keys of the families no code reads any more and writes nothing.

--apply gives each of them that has no expiry a 7 day life. It deletes nothing and leaves a life already set, so a
rerun after a lost connection goes on where the first one stopped. Keys of two families are kept while the document
made from them is missing: the scheduler hashes of a machine that never imported them, and the old execution rows of a
swarm with no fencing document.

--given FROM TO --end-in SECONDS --apply ends sooner the keys this command gave their 7 days in that time and nothing
read or wrote since, and no other.
"""

import argparse
import json
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from scripts.events.redis_state import RedisStateStore
from scripts.hive.auth import PREFIX as LOGINS
from scripts.scheduler.core import BUCKET as SCHEDULES
from scripts.swarm.fencing import BUCKET
from scripts.swarm.keyspace import ROOT
from scripts.swarm.sooner import LIFE_S, Sooner, add_options, chosen
from scripts.swarm.store import (
    PREFIX,
    redis_client,  # pyright: ignore[reportUnknownVariableType]
    store_errors,
)

PAGE = 5000
USED_SLACK_S = 10
IMPORTS, HASHES = "fencing-imports", "scheduler-hashes"
SCHEDULER = rf"((?:{ROOT}(?::hive:([^:]+))?|[^:]+:inst-[^:]+):scheduler:[^:]+)"
FAMILIES = {
    "scheduler-wakes": re.compile(rf"{SCHEDULER}:wake:.+"),
    HASHES: re.compile(rf"{SCHEDULER}:(?:entries|retired|due|pending)"),
    "state-history": re.compile(rf"(?:{PREFIX}|{LOGINS}):state:[^:]+:history:.+"),
    "order-acks": re.compile(rf"{ROOT}:hive:[^:]+:(?:run-)?orders:acks"),
    "reclaims": re.compile(rf"{PREFIX}:[^:]+:reclaims"),
    IMPORTS: re.compile(rf"{PREFIX}:([^:]+):(?:executions|executions-archive|controller-intents)"),
    "fleet-panic": re.compile(rf"{PREFIX}:fleet:(?:merged-fixes|errors|passes-ok|passes-failed)"),
}


@dataclass
class Count:
    keys: int = 0
    expiring: int = 0
    kept: int = 0
    given: int = 0


def pages(redis: Any) -> Iterator[list[str]]:
    cursor = 0
    while True:
        cursor, page = redis.scan(cursor, count=PAGE)
        yield page
        if cursor == 0:
            return


def _lives(redis: Any, keys: Sequence[str]) -> list[int]:
    with redis.pipeline(transaction=False) as pipe:
        for key in keys:
            pipe.ttl(key)
        return pipe.execute()


def _give(redis: Any, keys: Sequence[str]) -> int:
    with redis.pipeline(transaction=False) as pipe:
        for key in keys:
            pipe.expire(key, LIFE_S, nx=True)
        return sum(map(bool, pipe.execute()))


def _used_s(redis: Any, keys: Sequence[str]) -> list[float]:
    """The server's time in seconds when each key was last read or written; a missing key counts as used now."""
    with redis.pipeline(transaction=False) as pipe:
        for key in keys:
            pipe.object("idletime", key)
        pipe.time()
        *idle, (now, _) = pipe.execute()
    return [now - (quiet or 0) for quiet in idle]


def _marked(redis: Any, keys: Sequence[str], sooner: Sooner) -> list[str]:
    """The keys given their 7 days in the named time and neither read nor written since."""
    with redis.pipeline(transaction=False) as pipe:
        for key in keys:
            pipe.pexpiretime(key)
        given = [
            (key, ends / 1000 - LIFE_S) for key, ends in zip(keys, pipe.execute(), strict=True) if sooner.holds(ends)
        ]
    used = _used_s(redis, [key for key, _ in given])
    return [key for (key, at), last in zip(given, used, strict=True) if last <= at + USED_SLACK_S]


def _end(redis: Any, keys: Sequence[str], sooner: Sooner) -> int:
    """End the marked keys in one transaction, which a key that changes meanwhile stops with a WatchError."""
    with redis.pipeline() as pipe:
        pipe.watch(*keys)
        picked = _marked(redis, keys, sooner)
        pipe.multi()
        for key in picked:
            pipe.expire(key, sooner.end_in_s, xx=True)
        return sum(map(bool, pipe.execute()))


class Imported:
    """Whether the state document that is made from an old key exists, so that nothing reads the key again."""

    def __init__(self, redis: Any) -> None:
        self.redis = redis
        self.swarms: set[str] = set(redis.hkeys(RedisStateStore(redis, BUCKET).watch_key))
        self.machines: dict[str, bool] = {}

    def __call__(self, family: str, match: re.Match[str]) -> bool:
        if family == IMPORTS:
            return match[1] in self.swarms
        return family != HASHES or self._machine(match[1], match[2])

    def _machine(self, machine: str, hive: str | None) -> bool:
        if machine not in self.machines:
            states = RedisStateStore(self.redis, f"{SCHEDULES}-{hive}" if hive else SCHEDULES)
            entry = states.get(f"{machine}:entries".replace(":", "."))
            self.machines[machine] = entry is not None and "entries" in json.loads(entry.value)
        return self.machines[machine]


def run(redis: Any, names: Sequence[str], apply: bool, sooner: Sooner | None = None) -> dict[str, Count]:
    imported = Imported(redis)
    counts = {name: Count() for name in names}
    seen: set[str] = set()
    for page in pages(redis):
        found: dict[str, list[str]] = {name: [] for name in names}
        for key in page:
            for name in names:
                if key not in seen and (match := FAMILIES[name].fullmatch(key)):
                    seen.add(key)
                    counts[name].keys += 1
                    if imported(name, match):
                        found[name].append(key)
                    else:
                        counts[name].kept += 1
        for name, keys in found.items():
            if keys:
                lives = _lives(redis, keys)
                endless = [key for key, life in zip(keys, lives, strict=True) if life == -1]
                picked = _marked(redis, keys, sooner) if sooner else endless
                counts[name].expiring += sum(life >= 0 for life in lives)
                if not apply:
                    counts[name].given += len(picked)
                elif picked:
                    counts[name].given += _end(redis, picked, sooner) if sooner else _give(redis, picked)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks unread-keys", description=__doc__)
    parser.add_argument("families", nargs="*", metavar="FAMILY", help=f"All when none is named: {', '.join(FAMILIES)}")
    parser.add_argument("--apply", action="store_true", help="Give the counted keys their 7 day life")
    add_options(parser)
    args = parser.parse_args(argv)
    if unknown := sorted(set(args.families) - FAMILIES.keys()):
        parser.error(f"unknown family {', '.join(unknown)}; known: {', '.join(FAMILIES)}")
    names = list(dict.fromkeys(args.families)) or list(FAMILIES)
    sooner = chosen(parser, args)
    try:
        counts = run(redis_client(), names, args.apply, sooner)
    except store_errors() as exc:
        print(f"unread-keys: stopped by {type(exc).__name__}; run it again to go on", file=sys.stderr)
        return 1
    if sooner:
        done = f"made to end in {sooner.end_in_s} s" if args.apply else f"to end in {sooner.end_in_s} s"
    else:
        done = "given a 7 day life" if args.apply else "to give a 7 day life"
    for name, count in counts.items():
        print(f"{name}: {count.keys} keys, {count.expiring} expire already, {count.kept} kept, {count.given} {done}")
    total = sum(count.given for count in counts.values())
    print(f"unread-keys: {total} keys {done}" + ("" if args.apply else "; nothing was written, add --apply"))
    return 0
