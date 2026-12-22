"""One time: give every message that closed over seven days ago without a life the seven days a message gets when it
closes. Prints counts only and writes nothing without --apply; what --apply gives a life is gone once it ends.
"""

import argparse
import collections
import json
from importlib import import_module
from typing import Any

from scripts.inbox.store import CLOSED, CLOSED_LIFE_S, ROW_BATCH, InboxStore, now_ms
from scripts.swarm.keyspace import ROOT

OLD = "closed over 7 days ago without a life"
RECENT = "closed within 7 days without a life"
ENDS = "closed with a life"
OPEN = "open"
SET = "given 7 days"
CHANGED = "changed meanwhile, run it again"


def _worlds(redis: Any) -> dict[str, list[str]]:
    """Every item id per hive member whose keys hold it, '' for the controller's own."""
    found: dict[str, list[str]] = {}
    for key in redis.scan_iter(match=f"{ROOT}:*inbox:item:*", count=1000):
        namespace, _, item_id = str(key).partition(":inbox:item:")
        if namespace == ROOT or namespace.startswith(f"{ROOT}:hive:"):
            found.setdefault(namespace.removeprefix(ROOT).removeprefix(":hive:"), []).append(item_id)
    return found


def _read(inbox: InboxStore, ids: list[str], now: int) -> tuple[collections.Counter[str], dict[str, str]]:
    """How many of ids are in each case, and the address of each one closed over seven days ago without a life."""
    with inbox.redis.pipeline(transaction=False) as pipe:
        for item_id in ids:
            pipe.hmget(inbox.key("item", item_id), "state", "updated_at", "address")
            pipe.pttl(inbox.key("item", item_id))
        rows: list[Any] = pipe.execute()
    counts: collections.Counter[str] = collections.Counter()
    old: dict[str, str] = {}
    for item_id, (state, updated_at, address), life in zip(ids, rows[::2], rows[1::2]):
        if state not in CLOSED:
            counts[OPEN] += state is not None
        elif life >= 0:
            counts[ENDS] += 1
        elif int(updated_at) > now - CLOSED_LIFE_S * 1000:
            counts[RECENT] += 1
        else:
            counts[OLD] += 1
            old[item_id] = address
    return counts, old


def _give(inbox: InboxStore, ids: list[str], now: int) -> int:
    """Give the old ones of ids their life in one transaction; 0 when one of them changed meanwhile."""
    from redis.exceptions import WatchError

    with inbox.redis.pipeline() as pipe:
        try:
            pipe.watch(*(inbox.key("item", item_id) for item_id in ids))
            old = _read(inbox, ids, now)[1]
            pipe.multi()
            for item_id, address in old.items():
                inbox.stage_end(pipe, item_id, address)
            pipe.execute()
        except WatchError:
            return 0
    return len(old)


def run(redis: Any, apply: bool, now: int) -> dict[str, int]:
    counts: collections.Counter[str] = collections.Counter({OLD: 0, RECENT: 0, ENDS: 0, OPEN: 0})
    for world, ids in sorted(_worlds(redis).items()):
        inbox = InboxStore(redis, world=world)
        for start in range(0, len(ids), ROW_BATCH):
            found, old = _read(inbox, ids[start : start + ROW_BATCH], now)
            counts += found
            if apply and old:
                given = _give(inbox, list(old), now)
                counts[SET] += given
                counts[CHANGED] += len(old) - given
    return {case: counts[case] for case in (OLD, RECENT, ENDS, OPEN, *((SET, CHANGED) if apply else ()))}


def main(argv: list[str] | None = None) -> int:
    swarm_store: Any = import_module("scripts.swarm.store")
    parser = argparse.ArgumentParser(prog="python -m scripts.inbox.closed_life", description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write; without it only count")
    args = parser.parse_args(argv)
    print(json.dumps(run(swarm_store.redis_client(), args.apply, now_ms())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
