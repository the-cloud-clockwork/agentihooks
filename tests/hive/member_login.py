"""A hive member's rights on the Redis fake: it reads every key of the swarm and writes the ones auth.writable_keys names,
the list its NATS login is granted from, so a command that writes any other key is refused in a test as it is live."""

from typing import Any

from scripts.hive import auth
from scripts.swarm.keyspace import ROOT

CATEGORIES = ("+@all", "-@admin", "-@dangerous")
CHANNELS = (f"{ROOT}:*",)


def keys(member_id: str, master: bool = False) -> tuple[str, ...]:
    return (f"%R~{ROOT}:*", *(f"~{pattern}" for pattern in auth.writable_keys(member_id, master)))


def login(admin: Any, member_id: str, master: bool = False) -> dict[str, str]:
    """Make the member's user on admin's server, and return what a client logs in with."""
    username, word = f"hive-{member_id}", f"login-of-{member_id}"
    admin.acl_setuser(
        username,
        enabled=True,
        reset=True,
        passwords=[f"+{word}"],
        categories=CATEGORIES,
        keys=keys(member_id, master),
        channels=CHANNELS,
    )
    return {"username": username, "password": word}
