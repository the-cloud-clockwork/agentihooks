"""One time: give every message that closed over seven days ago without a life the seven days a message gets when it
closes. Prints counts only and writes nothing without --apply; what --apply gives a life is gone once it ends. Until
then --undo --apply takes the life off every closed message again.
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
TAKEN = "life taken off"
CHANGED = "changed meanwhile, run it again"


def _worlds(redis: Any) -> dict[str, list[str]]:
    """Every item id per hive member whose keys hold it, '' for the controller's own."""
    found: dict[str, list[str]] = {}
    for key in redis.scan_iter(match=f"{ROOT}:*inbox:item:*", count=1000):
        namespace, _, item_id = str(key).partition(":inbox:item:")
        if namespace == ROOT or namespace.startswith(f"{ROOT}:hive:"):
            found.setdefault(namespace.removeprefix(ROOT).removeprefix(":hive:"), []).append(item_id)
    return found


def _read(inbox: InboxStore, ids: list[str], now: int, wanted: str) -> tuple[collections.Counter[str], dict[str, str]]:
    """How many of ids are in each case, and the address of each one in the wanted case."""
    with inbox.redis.pipeline(transaction=False) as pipe:
        for item_id in ids:
            pipe.hmget(inbox.key("item", item_id), "state", "updated_at", "address")
            pipe.pttl(inbox.key("item", item_id))
        rows: list[Any] = pipe.execute()
    cases = {
        item_id: (_case(state, updated_at, life, now), address)
        for item_id, (state, updated_at, address), life in zip(ids, rows[::2], rows[1::2])
        if state is not None
    }
    counts = collections.Counter(case for case, _ in cases.values())
    return counts, {item_id: address for item_id, (case, address) in cases.items() if case == wanted}


def _case(state: str, updated_at: str, life_ms: int, now: int) -> str:
    if state not in CLOSED:
        return OPEN
    if 0 <= life_ms <= CLOSED_LIFE_S * 1000:
        return ENDS
    return RECENT if int(updated_at) > now - CLOSED_LIFE_S * 1000 else OLD


def _write(inbox: InboxStore, ids: list[str], now: int, wanted: str) -> int:
    """Give the ids in the wanted case their life, or take it off, in one transaction; 0 when one of them changed."""
    from redis.exceptions import WatchError

    with inbox.redis.pipeline() as pipe:
        try:
            pipe.watch(*(inbox.key("item", item_id) for item_id in ids))
            found = _read(inbox, ids, now, wanted)[1]
            pipe.multi()
            for item_id, address in found.items():
                (inbox.stage_keep if wanted == ENDS else inbox.stage_end)(pipe, item_id, address)
            pipe.execute()
        except WatchError:
            return 0
    return len(found)


def run(redis: Any, apply: bool, now: int, undo: bool = False) -> dict[str, int]:
    wanted, done = (ENDS, TAKEN) if undo else (OLD, SET)
    counts: collections.Counter[str] = collections.Counter()
    for world, ids in sorted(_worlds(redis).items()):
        inbox = InboxStore(redis, world=world)
        for start in range(0, len(ids), ROW_BATCH):
            found, picked = _read(inbox, ids[start : start + ROW_BATCH], now, wanted)
            counts += found
            if apply and picked:
                written = _write(inbox, list(picked), now, wanted)
                counts[done] += written
                counts[CHANGED] += len(picked) - written
    return {case: counts[case] for case in (OLD, RECENT, ENDS, OPEN, *((done, CHANGED) if apply else ()))}


def main(argv: list[str] | None = None) -> int:
    swarm_store: Any = import_module("scripts.swarm.store")
    parser = argparse.ArgumentParser(prog="python -m scripts.inbox.closed_life", description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write; without it only count")
    parser.add_argument("--undo", action="store_true", help="take the life off every closed message that has one")
    args = parser.parse_args(argv)
    print(json.dumps(run(swarm_store.redis_client(), args.apply, now_ms(), args.undo)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
