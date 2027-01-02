from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.inbox.seats import SeatRegistry
from scripts.swarm import naming, store
from scripts.swarm_ledger import ledger_gate, storage
from scripts.swarm_ledger.repository import sqlite
from scripts.swarm_v2 import front_door

MASTERS = tuple(naming.build("master", "abcdef", number) for number in (1, 2, 3))
ENGINEER = naming.build("engineer", "abcdef", 4)
SLAVE = naming.build("slave", "abcdef", 5)
SLUG = "gate-front-door"


def document() -> dict[str, Any]:
    members = {name: {"role": "orchestrator", "handled_rev": 0} for name in MASTERS}
    for name in MASTERS[:2]:
        members[name]["left_at"] = 1
    members[ENGINEER] = {"role": "member", "handled_rev": 0}
    members[SLAVE] = {"role": "orchestrator", "handled_rev": 0}
    events = [
        {"rev": rev, "by": "operator", "kind": "chat", "target": "chat", "text": text}
        for rev, text in enumerate(("status?", "and now?", f"@{ENGINEER} your result?"), 1)
    ]
    return {"_meta": {"rev": 3, "members": members, "events": events}, "tasks": [], "phases": [{"id": "p"}]}


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Mock]:
    repository = sqlite.SQLiteLedgerRepository(tmp_path / sqlite.DATABASE)
    repository.import_document(SLUG, document())
    monkeypatch.setattr(storage, "store", lambda unused: tmp_path)
    monkeypatch.setattr(storage, "shared", lambda: None)
    client = Mock()
    client.hget.return_value = None
    client.get.return_value = None
    client.hgetall.return_value = {"occupant": MASTERS[2], "generation": "3"}
    monkeypatch.setattr(store, "shared_client", lambda: client)
    return tmp_path, client


def owed(directory: Path, name: str, prompt: bool = False) -> list[int]:
    state = storage.read_prompt(directory, SLUG, name, ())[0] if prompt else storage.read_gate(directory, SLUG, name)
    assert state is not None
    return [event["rev"] for event in ledger_gate.unhandled_for(state["_meta"], name)]


@pytest.mark.parametrize("name", (*MASTERS, ENGINEER, SLAVE))
@pytest.mark.feature("ledger-gate-front-door-owner")
def test_only_the_front_door_holder_owes_unnamed_lines(ledger: tuple[Path, Mock], name: str) -> None:
    directory, _ = ledger
    assert owed(directory, name) == ([1, 2] if name == MASTERS[2] else [3] if name == ENGINEER else [])


@pytest.mark.parametrize("name", (*MASTERS, ENGINEER, SLAVE))
@pytest.mark.feature("ledger-gate-front-door-owner")
def test_an_empty_front_door_leaves_unnamed_lines_unowned(ledger: tuple[Path, Mock], name: str) -> None:
    directory, client = ledger
    client.hgetall.return_value = {"generation": "4"}
    assert owed(directory, name) == ([3] if name == ENGINEER else [])


@pytest.mark.parametrize("prompt", (False, True))
@pytest.mark.feature("ledger-gate-front-door-owner")
def test_each_gate_reads_the_seat_once_for_all_pending_lines(ledger: tuple[Path, Mock], prompt: bool) -> None:
    directory, client = ledger
    assert owed(directory, MASTERS[2], prompt) == [1, 2]
    client.hgetall.assert_called_once_with(SeatRegistry(client).key(front_door.seat(SLUG)))


@pytest.mark.feature("ledger-gate-front-door-owner")
def test_the_next_gate_sees_a_new_holder_without_a_cached_owner(ledger: tuple[Path, Mock]) -> None:
    directory, client = ledger
    assert owed(directory, MASTERS[2]) == [1, 2]
    client.hgetall.return_value = {"occupant": MASTERS[1], "generation": "4"}
    assert owed(directory, MASTERS[2]) == []
    assert owed(directory, MASTERS[1]) == [1, 2]


@pytest.mark.feature("ledger-gate-front-door-owner")
def test_the_registered_fresh_check_proves_seat_ownership() -> None:
    from scripts.feature_checks.registered import gate_front_door_owner

    assert gate_front_door_owner.check()


@pytest.mark.feature("ledger-gate-front-door-owner")
@pytest.mark.parametrize("leader", (*MASTERS[:2], None, SLAVE))
def test_the_fresh_check_rejects_a_wrong_or_empty_seat_reader(
    monkeypatch: pytest.MonkeyPatch, leader: str | None
) -> None:
    from scripts.feature_checks import gate_front_door
    from scripts.swarm_ledger.repository import gate_read

    monkeypatch.setattr(gate_read, "lead", lambda slug: leader)
    assert not gate_front_door.holds()
