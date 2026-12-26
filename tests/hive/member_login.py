"""A hive member's rights on the swarm's store: it reads every key of the swarm and writes the ones auth.writable_keys
names, the list its NATS login is granted from."""

from fnmatch import fnmatchcase
from typing import Any

import pytest

from scripts.events.bus import StateConflict
from scripts.hive import auth, hive_state
from scripts.storage.errors import NotPermitted
from scripts.swarm.keyspace import ROOT
from tests.redis_key_guard import READS
from tests.store_double import StoreDouble, StoreServer

EVERY_ARGUMENT = ("DEL", "UNLINK", "RENAME", "RENAMENX")


def _written(command: tuple[Any, ...]) -> list[str]:
    """The keys a command writes, a step's keys included, which come after its text and their number."""
    name = str(command[0]).upper()
    if name in READS or name == "PUBLISH":
        return []
    if name == "EVAL":
        return [str(key) for key in command[3 : 3 + int(command[2])]]
    return [str(key) for key in (command[1:] if name in EVERY_ARGUMENT else command[1:2])]


class Member(StoreDouble):
    """The client of a hive member, refused a write outside auth.writable_keys as its NATS login is. Naming a key's last
    part in without takes that grant away."""

    def __init__(self, server: StoreServer, member_id: str = "m1", without: tuple[str, ...] = ()) -> None:
        super().__init__(server)
        taken = tuple(f":{part}" for part in without)
        self.granted = tuple(key for key in auth.writable_keys(member_id) if not key.endswith(taken))
        self.wrote: set[str] = set()

    def see(self, *command: Any, alone: bool = True) -> None:
        for key in _written(command):
            if not any(fnmatchcase(key, pattern) for pattern in self.granted):
                raise NotPermitted(f"no permission to write {key}")
            self.wrote.add(key)
        super().see(*command, alone=alone)


def keys(member_id: str, master: bool = False) -> tuple[str, ...]:
    return (f"%R~{ROOT}:*", *(f"~{pattern}" for pattern in auth.writable_keys(member_id, master)))


def refuse_index_once(monkeypatch: pytest.MonkeyPatch, why: str) -> None:
    """Let the store refuse the next write of the hive index, and answer again after it."""
    indexed = hive_state.indexed

    def refuse(client: object, member_id: str, present: bool) -> None:
        monkeypatch.setattr(hive_state, "indexed", indexed)
        raise StateConflict(why)

    monkeypatch.setattr(hive_state, "indexed", refuse)
