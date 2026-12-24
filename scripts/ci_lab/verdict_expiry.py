"""The one off expiry of the verdicts stored before their kinds had one:
python -m scripts.ci_lab verdict-expiry [--apply | --clear] [--redis URL]. With no flag it counts the index entries of
every `store.EXPIRING` kind and writes nothing. --apply gives each entry that has no expiry `store.EXPIRY_S` from now
and leaves one that already expires as it is, so a rerun renews nothing. --clear takes the expiry off every entry of
those kinds, the ones stored with it included. It scans, which the lab's own Redis user may not."""

import argparse
import sys
from collections.abc import Mapping, Sequence
from itertools import batched
from typing import Any

from scripts.ci_lab import contract
from scripts.ci_lab.store import EXPIRING, EXPIRY_S, INDEX

__all__ = ["PAGE", "apply", "clear", "entries", "main", "unexpiring"]

PAGE = 1000


def entries(client: Any, kind: str) -> list[str]:
    """Return the index entries of a kind, each once, though a scan may repeat one."""
    return sorted(set(client.scan_iter(match=f"{INDEX}{kind}:*", count=PAGE)))


def unexpiring(client: Any, keys: Sequence[str]) -> list[str]:
    """Return the keys that exist and have no expiry."""
    found: list[str] = []
    for page in batched(keys, PAGE):
        pipe = client.pipeline(transaction=False)
        for key in page:
            pipe.ttl(key)
        found.extend(key for key, ttl in zip(page, pipe.execute()) if ttl == -1)
    return found


def apply(client: Any, keys: Sequence[str]) -> int:
    """Give each key that still has no expiry `EXPIRY_S` from now and return how many took it."""
    given = 0
    for page in batched(keys, PAGE):
        pipe = client.pipeline(transaction=False)
        for key in page:
            pipe.expire(key, EXPIRY_S, nx=True)
        given += sum(pipe.execute())
    return given


def clear(client: Any, keys: Sequence[str]) -> int:
    """Take the expiry off each key and return how many had one."""
    cleared = 0
    for page in batched(keys, PAGE):
        pipe = client.pipeline(transaction=False)
        for key in page:
            pipe.persist(key)
        cleared += sum(pipe.execute())
    return cleared


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """Count, expire or clear the entries of each expiring kind and print one line per kind."""
    parser = argparse.ArgumentParser(prog="python -m scripts.ci_lab verdict-expiry")
    chosen = parser.add_mutually_exclusive_group()
    chosen.add_argument("--apply", action="store_true")
    chosen.add_argument("--clear", action="store_true")
    parser.add_argument("--redis", default=environ.get(contract.REDIS_URL))
    arguments = parser.parse_args(argv)
    if not arguments.redis:
        parser.error(f"--redis or {contract.REDIS_URL} names the lab Redis")
    from scripts.storage.redis_backend import redis

    factory: Any = redis.Redis
    client = factory.from_url(arguments.redis, decode_responses=True)
    for kind in EXPIRING:
        keys = entries(client, kind)
        kept = unexpiring(client, keys)
        line = f"{kind}: {len(keys)} verdicts, {len(kept)} with no expiry, {len(keys) - len(kept)} expiring or gone"
        if arguments.apply:
            line += f"; gave {apply(client, kept)} an expiry of {EXPIRY_S} s"
        elif arguments.clear:
            line += f"; took the expiry off {clear(client, keys)}"
        else:
            line += f"; --apply would give {len(kept)} an expiry of {EXPIRY_S} s"
        sys.stdout.write(f"{line}\n")
    return 0
