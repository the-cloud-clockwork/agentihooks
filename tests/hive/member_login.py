"""A hive member's rights on the Redis fake: it reads every key of the swarm and writes the ones auth.writable_keys names,
the list its NATS login is granted from, so a command that writes any other key is refused in a test as it is live."""

from typing import Any, TypedDict

import pytest

from scripts.events.bus import StateConflict
from scripts.hive import auth, hive_state
from scripts.swarm.keyspace import ROOT

CATEGORIES = ("+@all", "-@admin", "-@dangerous")
CHANNELS = (f"{ROOT}:*",)


def keys(member_id: str, master: bool = False) -> tuple[str, ...]:
    return (f"%R~{ROOT}:*", *(f"~{pattern}" for pattern in auth.writable_keys(member_id, master)))


class Login(TypedDict):
    username: str
    password: str


def login(admin: Any, member_id: str, master: bool = False) -> Login:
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


def refuse_index_once(monkeypatch: pytest.MonkeyPatch, why: str) -> None:
    """Let the store refuse the next write of the hive index, and answer again after it."""
    indexed = hive_state.indexed

    def refuse(client: object, member_id: str, present: bool) -> None:
        monkeypatch.setattr(hive_state, "indexed", indexed)
        raise StateConflict(why)

    monkeypatch.setattr(hive_state, "indexed", refuse)
