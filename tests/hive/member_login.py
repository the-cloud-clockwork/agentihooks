"""A hive member's rights on the swarm's store: it reads every key of the swarm and writes the ones auth.writable_keys
names, the list its NATS login is granted from."""

import pytest

from scripts.events.bus import StateConflict
from scripts.hive import auth, hive_state
from scripts.swarm.keyspace import ROOT


def keys(member_id: str, master: bool = False) -> tuple[str, ...]:
    return (f"%R~{ROOT}:*", *(f"~{pattern}" for pattern in auth.writable_keys(member_id, master)))


def refuse_index_once(monkeypatch: pytest.MonkeyPatch, why: str) -> None:
    """Let the store refuse the next write of the hive index, and answer again after it."""
    indexed = hive_state.indexed

    def refuse(client: object, member_id: str, present: bool) -> None:
        monkeypatch.setattr(hive_state, "indexed", indexed)
        raise StateConflict(why)

    monkeypatch.setattr(hive_state, "indexed", refuse)
