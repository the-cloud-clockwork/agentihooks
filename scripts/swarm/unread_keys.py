"""agentihooks unread-keys: counts the Redis keys of the families no code reads any more and writes nothing.

--apply gives each of them that has no expiry a 7 day life. It deletes nothing and leaves a life already set, so a
rerun after a lost connection goes on where the first one stopped. Keys of two families are kept while the document
made from them is missing: the scheduler hashes of a machine that never imported them, and the old execution rows of a
swarm with no fencing document.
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
from scripts.swarm.sooner import LIFE_S
from scripts.swarm.store import PREFIX, store_errors

PAGE = 5000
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


def run(redis: Any, names: Sequence[str], apply: bool) -> dict[str, Count]:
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
                counts[name].expiring += sum(life >= 0 for life in lives)
                if not apply:
                    counts[name].given += len(endless)
                elif endless:
                    counts[name].given += _give(redis, endless)
    return counts


def main(argv: list[str] | None = None) -> int:
    from scripts.swarm.store import redis_client  # pyright: ignore[reportUnknownVariableType]

    parser = argparse.ArgumentParser(prog="agentihooks unread-keys", description=__doc__)
    parser.add_argument("families", nargs="*", metavar="FAMILY", help=f"All when none is named: {', '.join(FAMILIES)}")
    parser.add_argument("--apply", action="store_true", help="Give the counted keys their 7 day life")
    args = parser.parse_args(argv)
    if unknown := sorted(set(args.families) - FAMILIES.keys()):
        parser.error(f"unknown family {', '.join(unknown)}; known: {', '.join(FAMILIES)}")
    names = list(dict.fromkeys(args.families)) or list(FAMILIES)
    try:
        counts = run(redis_client(), names, args.apply)
    except store_errors() as exc:
        print(f"unread-keys: stopped by {type(exc).__name__}; run it again to go on", file=sys.stderr)
        return 1
    done = "given a 7 day life" if args.apply else "to give a 7 day life"
    for name, count in counts.items():
        print(f"{name}: {count.keys} keys, {count.expiring} expire already, {count.kept} kept, {count.given} {done}")
    total = sum(count.given for count in counts.values())
    print(f"unread-keys: {total} keys {done}" + ("" if args.apply else "; nothing was written, add --apply"))
    return 0
