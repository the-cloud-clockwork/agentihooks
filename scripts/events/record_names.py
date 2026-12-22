"""How the swarm's Redis keys are named as records of a NATS bucket.

A login that may read a bucket reads all of it, so the login keys, which no hive may read, go to LOGIN_BUCKET.

A key is one head record and, once its value is large, parts beside it. The colons of the key become the dots of the
subject, so a login may be given the records of one key pattern and no other.
"""

import re
from collections.abc import Iterable

from scripts.swarm.keyspace import ROOT

BUCKET = "swarm-records"
LOGIN_BUCKET = "swarm-login-records"
LAB_BUCKET = "ci-lab-records"
LOGIN_ROOT = f"{ROOT}-hive"
BUCKETS = {LOGIN_ROOT: LOGIN_BUCKET, "agentihooks-ci": LAB_BUCKET}
GATE = "_gate"
HEADS, PARTS, CHECKS = "k", "p", "_check"
BELL = "agentihooks.bell."
PLAIN = re.compile(r"[^A-Za-z0-9_-]")


def token(part: str) -> str:
    """part as one subject token: any other character than a letter, a digit, _ or - is written =XX, none as =."""
    if not part:
        return "="
    return PLAIN.sub(lambda found: "".join(f"={byte:02X}" for byte in found.group().encode()), part)


def bucket_of(key: str) -> str:
    """The bucket that holds a key, or the keys a pattern names."""
    return BUCKETS.get(key.split(":", 1)[0], BUCKET)


def covering(pattern: str) -> list[str]:
    """The subjects of every record of the keys a Redis pattern names: their heads, then their parts.

    A * in a pattern stands for one whole segment of a key, the last one for the rest of the key. A part is named by its
    key, the generation of the value and its own name."""
    *front, last = pattern.split(":")
    named = ["*" if segment == "*" else token(segment) for segment in front]
    root = f"$KV.{bucket_of(pattern)}."
    if last == "*":
        return [root + ".".join((kind, *named, ">")) for kind in (HEADS, PARTS)]
    return [root + ".".join((HEADS, *named, token(last))), root + ".".join((PARTS, *named, token(last), "*", "*"))]


def confirms(bucket: str) -> str:
    """Where a reader of a bucket confirms what it got; the server sends a consumer with flow control about 2 MiB ahead."""
    return f"$JS.FC.KV_{bucket}.>"


def service_publish(logins: Iterable[str]) -> list[str]:
    """What a service of the hub publishes to use the records, beside the stream reads its login has: every key but the
    login ones, and of those the patterns in logins. The gate is left to a state admin."""
    held = (BUCKET, LOGIN_BUCKET)
    return [
        *(f"$JS.API.DIRECT.GET.KV_{bucket}" for bucket in held),
        *map(confirms, held),
        *(subject for pattern in (f"{ROOT}:*", *logins) for subject in covering(pattern)),
        *(f"$KV.{bucket}.{CHECKS}.*" for bucket in held),
        f"{BELL}*",
    ]


def lab_publish() -> list[str]:
    """What the CI lab's scheduler publishes to keep its state in its own bucket: every key, and not the gate."""
    held = f"$KV.{LAB_BUCKET}."
    return [
        *(f"$JS.API.{verb}.KV_{LAB_BUCKET}" for verb in ("STREAM.INFO", "STREAM.MSG.GET", "CONSUMER.CREATE")),
        f"$JS.API.DIRECT.GET.KV_{LAB_BUCKET}",
        confirms(LAB_BUCKET),
        *(f"{held}{kind}.>" for kind in (HEADS, PARTS)),
        f"{held}{CHECKS}.*",
    ]


def lab_upkeep() -> list[str]:
    """What the hub publishes to name the gate of the lab's bucket and drop its old parts, beside the stream reads its
    login has."""
    held = f"$KV.{LAB_BUCKET}."
    return [
        f"$JS.API.DIRECT.GET.KV_{LAB_BUCKET}",
        confirms(LAB_BUCKET),
        f"{held}{GATE}",
        f"{held}{PARTS}.>",
        f"{held}{CHECKS}.*",
    ]
