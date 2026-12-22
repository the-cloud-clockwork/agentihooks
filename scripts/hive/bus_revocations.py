"""Which hive members may still hold a working NATS credential.

On a swarm that uses the bus, a member counts as ended there only once NATS confirmed its revocation. Until then it is
listed as unsent under its id and its name, from before the first step that ends it, whoever ends it and with
whatever settings.
"""

import os
import re
from collections.abc import Mapping
from typing import Any

from scripts.events.config import BACKEND_ENV
from scripts.swarm.keyspace import ROOT

PREFIX = f"{ROOT}-hive"
REVOKED = f"{PREFIX}:nats-revoked"
USED = f"{PREFIX}:nats-credentials-issued"
UNSENT = f"{PREFIX}:nats-revocations-unsent"
ENDED = f"{PREFIX}:nats-credentials-ended"
MEMBER_ID = re.compile("[0-9a-f]{16}")


def reused(member_id: str) -> bool:
    """Whether this id gets a new credential after a revocation: the root hive's, never a member's."""
    from scripts.swarm.probe import ROOT as ROOT_HIVE

    return member_id == ROOT_HIVE


def used(redis: Any, environ: Mapping[str, str] = os.environ) -> bool:
    """Whether hives of this Redis may hold NATS credentials, whatever settings the calling shell carries."""
    return environ.get(BACKEND_ENV) == "nats" or bool(redis.exists(USED, REVOKED, UNSENT))


def issued(redis: Any) -> None:
    redis.set(USED, 1)


def unsent(redis: Any, given: str) -> list[str]:
    """The ended members with this id or name whose revocation NATS has not confirmed."""
    held: dict[str, str] = redis.hgetall(UNSENT)
    return sorted(member_id for member_id, name in held.items() if given and given in (member_id, name))


def name_of(redis: Any, member_id: str) -> str | None:
    return redis.hget(UNSENT, member_id)


def begin(redis: Any, member_id: str, name: str | None, signed: bool = False) -> list[str]:
    """List a member as unsent before it is ended, and return every id of its name NATS has yet to confirm."""
    if not (signed or used(redis)):
        return []
    if reused(member_id):
        return [member_id]
    confirmed = redis.sismember(ENDED, member_id)
    if name is not None and not confirmed:
        redis.hset(UNSENT, member_id, name)
    found = {*unsent(redis, member_id), *unsent(redis, name or "")}
    if MEMBER_ID.fullmatch(member_id) and not confirmed:
        found.add(member_id)
    return sorted(found)


def confirm(redis: Any, member_id: str) -> None:
    if reused(member_id):
        return
    redis.sadd(ENDED, member_id)
    redis.hdel(UNSENT, member_id)
