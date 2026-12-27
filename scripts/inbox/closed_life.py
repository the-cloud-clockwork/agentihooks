"""One time: give every message that closed over seven days ago without a life the seven days a message gets when it
closes. Prints counts only and writes nothing without --apply; what --apply gives a life is gone once it ends. Until
then --undo --apply takes the life off every closed message again. --given FROM TO --end-in SECONDS --apply ends the
messages this command gave their seven days in that time sooner, and no other.
"""

import argparse
import collections
import json
import time
from importlib import import_module
from itertools import batched
from typing import Any

from scripts.inbox.store import CLOSED, CLOSED_LIFE_S, ENDING, ITEM_KEYS, InboxStore, now_ms
from scripts.swarm.keyspace import ROOT
from scripts.swarm.sooner import Sooner, add_options, chosen

OLD = "closed over 7 days ago without a life"
RECENT = "closed within 7 days without a life"
ENDS = "closed with a life"
OPEN = "open"
SET = "given 7 days"
TAKEN = "life taken off"
MARKED = "closed over 7 days ago and given 7 days in that time"
SOONER = "made to end sooner"
CHANGED = "changed meanwhile, run it again"
SWEEP_AFTER_MS = 5000
PAGE = 100
PAUSE_S = 0.5


def _worlds(redis: Any) -> dict[str, list[str]]:
    """Every item id per hive member whose keys hold it, '' for the controller's own."""
    found: dict[str, list[str]] = {}
    for root in (ROOT, f"{ROOT}:hive:*"):
        for key in redis.key_names(f"{root}:inbox:item:*"):
            namespace, _, item_id = str(key).partition(":inbox:item:")
            found.setdefault(namespace.removeprefix(ROOT).removeprefix(":hive:"), []).append(item_id)
    return found


def _read(
    inbox: InboxStore, ids: list[str], now: int, wanted: str, sooner: Sooner | None
) -> tuple[collections.Counter[str], dict[str, str]]:
    """How many of ids are in each case, and the address of each one in the wanted case."""
    with inbox.redis.pipeline(transaction=False) as pipe:
        for item_id in ids:
            pipe.hmget(inbox.key("item", item_id), "state", "updated_at", "address")
            pipe.pttl(inbox.key("item", item_id))
            pipe.pexpiretime(inbox.key("item", item_id))
        rows: list[Any] = pipe.execute()
    cases = {
        item_id: (
            MARKED
            if sooner and sooner.holds(ends) and _old(state, updated_at, ends - CLOSED_LIFE_S * 1000)
            else _case(state, updated_at, life, now),
            address,
        )
        for item_id, (state, updated_at, address), life, ends in zip(ids, rows[::3], rows[1::3], rows[2::3])
        if state is not None
    }
    counts = collections.Counter(case for case, _ in cases.values())
    return counts, {item_id: address for item_id, (case, address) in cases.items() if case == wanted}


def _old(state: str, updated_at: str, now: int) -> bool:
    return state in CLOSED and int(updated_at) <= now - CLOSED_LIFE_S * 1000


def _case(state: str, updated_at: str, life_ms: int, now: int) -> str:
    if state not in CLOSED:
        return OPEN
    if 0 <= life_ms <= CLOSED_LIFE_S * 1000:
        return ENDS
    return OLD if _old(state, updated_at, now) else RECENT


def _stage(inbox: InboxStore, pipe: Any, item_id: str, address: str, sooner: Sooner | None, undo: bool) -> None:
    """The sweep looks SWEEP_AFTER_MS after the end, because a record it still finds waits an hour for the next look."""
    if sooner is None:
        (inbox.stage_keep if undo else inbox.stage_end)(pipe, item_id, address)
        return
    end = now_ms() + sooner.end_in_s * 1000
    for kind in ITEM_KEYS:
        pipe.pexpireat(inbox.key(kind, item_id), end)
    pipe.zadd(inbox.key(ENDING), {f"{item_id}\n{address}": end + SWEEP_AFTER_MS})


def _write(inbox: InboxStore, ids: list[str], now: int, wanted: str, sooner: Sooner | None) -> int:
    """Give the ids in the wanted case their life or end, or take it off, in one transaction; 0 when one of them
    changed."""
    from scripts.storage.errors import Changed

    with inbox.redis.pipeline() as pipe:
        try:
            pipe.watch(*(inbox.key("item", item_id) for item_id in ids))
            found = _read(inbox, ids, now, wanted, sooner)[1]
            pipe.multi()
            for item_id, address in found.items():
                _stage(inbox, pipe, item_id, address, sooner, wanted == ENDS)
            pipe.execute()
        except Changed:
            return 0
    return len(found)


def run(redis: Any, apply: bool, now: int, undo: bool = False, sooner: Sooner | None = None) -> dict[str, int]:
    wanted, done = (MARKED, SOONER) if sooner else (ENDS, TAKEN) if undo else (OLD, SET)
    cases = (*((MARKED,) if sooner else ()), OLD, RECENT, ENDS, OPEN)
    counts: collections.Counter[str] = collections.Counter()
    pages = [(world, page) for world, ids in sorted(_worlds(redis).items()) for page in batched(ids, PAGE)]
    for number, (world, page) in enumerate(pages):
        if number:
            time.sleep(PAUSE_S)
        inbox = InboxStore(redis, world=world)
        found, picked = _read(inbox, [*page], now, wanted, sooner)
        counts += found
        if apply and picked:
            written = _write(inbox, list(picked), now, wanted, sooner)
            counts[done] += written
            counts[CHANGED] += len(picked) - written
    return {case: counts[case] for case in (*cases, *((done, CHANGED) if apply else ()))}


def main(argv: list[str] | None = None) -> int:
    swarm_store: Any = import_module("scripts.swarm.store")
    parser = argparse.ArgumentParser(prog="python -m scripts.inbox.closed_life", description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write; without it only count")
    parser.add_argument("--undo", action="store_true", help="take the life off every closed message that has one")
    add_options(parser)
    args = parser.parse_args(argv)
    sooner = chosen(parser, args)
    if sooner and args.undo:
        parser.error("--undo does not go with --end-in")
    print(json.dumps(run(swarm_store.redis_client(), args.apply, now_ms(), args.undo, sooner)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
