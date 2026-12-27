"""agentihooks swarm-key: prints one key of the swarm by its known name and writes nothing.

A hash prints as an object, a list, set, sorted set or stream as an array, a text as it is; text that holds JSON is
opened. A key that holds a credential is refused, and a value under a name such as token is hidden.
"""

import argparse
import json
import os
import re
import sys
from collections.abc import Callable
from typing import Any, cast

from hooks import secrets
from scripts.events.config import CREATE_ENV
from scripts.events.record_names import LOGIN_BUCKET, bucket_of
from scripts.swarm.store import store_errors

ABSENT, REFUSED = 1, 2
HIDDEN = "[hidden]"
NAMES = r"(?:token|secret|password|passwd|credential|api_?key|private_?key|seed|nkey|jwt)"
KEPT_APART = re.compile(rf"(?!t-).*{NAMES}s?(?:[-_.].*)?", re.IGNORECASE)
PRIVATE_FIELD = re.compile(rf"\w*(?:{NAMES}|credentials|auth|authorization|bearer|cookies?)", re.IGNORECASE)
SEED = re.compile(r"\bS[ACNOUX][A-Z2-7]{56}\b")
WHOLE: dict[str, Callable[[Any, str], Any]] = {
    "string": lambda redis, key: redis.get(key),
    "hash": lambda redis, key: redis.hgetall(key),
    "list": lambda redis, key: redis.lrange(key, 0, -1),
    "set": lambda redis, key: sorted(redis.smembers(key)),
    "zset": lambda redis, key: redis.zrange(key, 0, -1, withscores=True),
    "stream": lambda redis, key: redis.xrange(key),
}
COUNT = {"string": "strlen", "hash": "hlen", "list": "llen", "set": "scard", "zset": "zcard", "stream": "xlen"}


class Refused(Exception):
    pass


def private(key: str) -> bool:
    """Whether the name alone says that a key holds logins or tokens."""
    parts = key.split(":")
    return bucket_of(key) == LOGIN_BUCKET or parts[0].endswith("-hive") or any(map(KEPT_APART.fullmatch, parts))


def opened(value: Any, name: str = "") -> Any:
    """value with the JSON its texts hold in place of the text, and what a private name holds hidden."""
    if isinstance(value, str) and value[:1] in ("{", "["):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if value and not isinstance(value, (bool, int, float)) and PRIVATE_FIELD.fullmatch(name):
        return HIDDEN
    if isinstance(value, dict):
        return {str(field): opened(held, str(field)) for field, held in cast(dict[Any, Any], value).items()}
    if isinstance(value, (list, tuple)):
        return [opened(held) for held in cast(list[Any], value)]
    return value


def printed(value: Any, name: str) -> str:
    shown = opened(value, name)
    text = shown if isinstance(shown, str) else json.dumps(shown, indent=2, ensure_ascii=False)
    if SEED.search(text) or secrets.redact(text, mode="strict") != text:
        raise Refused
    return text


def read(redis: Any, key: str, field: str | None, asked: str) -> str | None:
    """What to print for a key, or None when the key or its field is not there."""
    kind = redis.type(key)
    if kind not in WHOLE:
        return None
    if field is not None and kind != "hash":
        raise TypeError(f"{key} is a {kind} and has no fields")
    if field is not None and not redis.hexists(key, field):
        return None
    if asked == "life":
        return str(redis.pttl(key))
    if asked == "count":
        return str(redis.hstrlen(key, field) if field is not None else getattr(redis, COUNT[kind])(key))
    value = redis.hget(key, field) if field is not None else WHOLE[kind](redis, key)
    return None if value is None else printed(value, field or "")


def main(argv: list[str] | None = None) -> int:
    from scripts.swarm.store import redis_client  # pyright: ignore[reportUnknownVariableType]

    parser = argparse.ArgumentParser(prog="agentihooks swarm-key", description=__doc__)
    parser.add_argument("key", help="The whole name, such as agentihooks:swarm:<slug>:tick-lock")
    parser.add_argument("field", nargs="?", help="One field of a hash")
    asked = parser.add_mutually_exclusive_group()
    asked.add_argument(
        "--count", dest="asked", action="store_const", const="count", help="How many members, or bytes of a text"
    )
    asked.add_argument(
        "--life", dest="asked", action="store_const", const="life", help="Milliseconds it still lives; -1 has no end"
    )
    args = parser.parse_args(argv)
    named = args.key if args.field is None else f"{args.key} {args.field}"
    refusal = f"swarm-key: refused, {args.key} holds a credential or a token"
    if private(args.key):
        print(refusal, file=sys.stderr)
        return REFUSED
    os.environ[CREATE_ENV] = "0"
    try:
        found = read(redis_client(), args.key, args.field, args.asked or "value")
    except Refused:
        print(refusal, file=sys.stderr)
        return REFUSED
    except TypeError as error:
        print(f"swarm-key: {error}", file=sys.stderr)
        return REFUSED
    except store_errors() as error:
        print(f"swarm-key: the store did not answer: {error}", file=sys.stderr)
        return REFUSED
    if found is None:
        print(f"swarm-key: nothing is kept under {named}", file=sys.stderr)
        return ABSENT
    print(found)
    return 0
