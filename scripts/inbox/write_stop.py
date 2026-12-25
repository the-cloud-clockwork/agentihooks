"""Takes the right to write the swarm's keys from the swarm's Redis users while those keys live in NATS.

Reads stay, and so does every right on keys that are not the swarm's. A Redis that starts again rebuilds its users
from its own file and so undoes the stop; writers names who may write.
"""

import re
from collections import Counter
from collections.abc import Iterable
from typing import Any

from scripts.hive import auth, hive_state
from scripts.inbox import redis_acl
from scripts.swarm.keyspace import ROOT

ACL_PATTERNS = (f"{ROOT}:*",)
ACL_CATEGORIES = ("+@all", "-@admin", "-@dangerous")

SWARM = (ROOT, f"{ROOT}-hive")
LAB = "agentihooks-ci"
MEMBER = "hive-"
WILDCARD = re.compile(r"[*?\[]")
USERS = frozenset(
    {"swarm", "swarm-worker", "swarm-ledger", "swarm-controller", "swarm-service", "swarm-nats-trust"}
)  # fmt: skip
NOT_THE_SWARM = frozenset({"ci-lab", "swarm-exporter"})

Rights = dict[str, list[str]]


def _enabled(redis: Any) -> dict[str, Any]:
    found = {str(user): redis.acl_getuser(user) for user in redis.acl_users()}
    return {user: held for user, held in found.items() if held and "on" in held["flags"]}


def _known(user: str) -> bool:
    return user in USERS or user.startswith(MEMBER)


def _rule(selector: Any) -> str:
    """A selector as ACL SETUSER takes it."""
    held: dict[str, str] = dict(zip(selector[::2], selector[1::2]))
    return f"({' '.join(part for name in ('commands', 'keys', 'channels') if (part := held.get(name)))})"


def rights(redis: Any) -> dict[str, Rights]:
    """The key patterns and selectors of every enabled user of the swarm, without a password."""
    return {
        user: {"keys": [*held["keys"]], "selectors": [_rule(selector) for selector in held.get("selectors") or ()]}
        for user, held in _enabled(redis).items()
        if _known(user)
    }


def _covers_the_swarm(keys: str) -> bool:
    """Whether a key pattern may match a swarm's key, one that is wider than the swarm's keys included."""
    fixed = WILDCARD.split(keys, maxsplit=1)[0]
    return any(fixed.startswith(f"{root}:") or f"{root}:".startswith(fixed) for root in SWARM)


def reading(patterns: Iterable[str]) -> list[str]:
    """patterns without the right to write the swarm's keys."""
    kept: list[str] = []
    for pattern in patterns:
        kind, _, keys = pattern.partition("~")
        if keys == "*" and kind != "%R":
            kept += ["%R~*", f"~{LAB}:*"]
        elif kind != "%R" and _covers_the_swarm(keys):
            if kind != "%W":
                kept.append(f"%R~{keys}")
        else:
            kept.append(pattern)
    return [*dict.fromkeys(kept)]


def _read_only(held: Rights) -> Rights:
    def rule(selector: str) -> str:
        words = selector[1:-1].split()
        return f"({' '.join(part for word in words for part in (reading([word]) if '~' in word else [word]))})"

    return {"keys": reading(held["keys"]), "selectors": [rule(selector) for selector in held["selectors"]]}


def writers(redis: Any) -> dict[str, Rights]:
    """The users who may write the swarm's keys, and their rights; none while the stop is in force."""
    return {user: held for user, held in rights(redis).items() if _read_only(held) != held}


def unknown(redis: Any) -> list[str]:
    """Enabled users and first parts of keys nobody told this module about, so nobody knows what a stop does to them."""
    users = [f"user {user}" for user in _enabled(redis) if not _known(user) and user not in NOT_THE_SWARM]
    heads = Counter(str(key).partition(":")[0] for key in redis.scan_iter(count=1000))
    return [*sorted(users), *(f"{heads[head]} keys of {head}" for head in sorted(heads.keys() - {*SWARM, LAB}))]


def give(redis: Any, users: dict[str, Rights]) -> None:
    """Set the rights of those of users that still exist."""
    if not users:
        return
    there = set(map(str, redis.acl_users()))
    for user, held in users.items():
        if user in there:
            redis.execute_command("ACL SETUSER", user, "resetkeys", *held["keys"], "clearselectors", *held["selectors"])
    redis_acl.save(redis)  # pyright: ignore[reportUnknownMemberType]


def stop(redis: Any) -> None:
    give(redis, {user: _read_only(held) for user, held in writers(redis).items()})


def member_keys(redis: Any, patterns: tuple[str, ...]) -> tuple[str, ...]:
    """The patterns a hive member is given: only the reading ones while the user who gives them may not write."""
    own = redis_acl.own_keys(redis)
    return tuple(reading(patterns)) if own and reading(own) == own else patterns


def acl_keys(member_id: str, master: bool = False) -> tuple[str, ...]:
    return (f"%R~{ROOT}:*", *(f"~{pattern}" for pattern in auth.writable_keys(member_id, master)))


def regrant(redis: Any) -> None:
    """Give the Redis user every hive member still has the rights its records name now."""
    capable = auth.masters(redis)
    members: list[str] = hive_state.index(redis)
    for member_id in members:
        keys = member_keys(redis, acl_keys(member_id, member_id in capable))
        redis_acl.regrant(redis, f"hive-{member_id}", ACL_CATEGORIES, keys, ACL_PATTERNS)
    redis_acl.save(redis)


def strays(redis: Any, source: Any) -> list[str]:
    """The hive users on redis whose hive is not in the index source holds."""
    kept = {f"{MEMBER}{member_id}" for member_id in hive_state.index(source)}
    return sorted({user for user in map(str, redis.acl_users()) if user.startswith(MEMBER)} - kept)
