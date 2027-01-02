import json
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any, cast

import pytest

from scripts.swarm import naming
from scripts.swarm_ledger import ledger_gate, ledger_hook, storage
from scripts.swarm_ledger.repository import postgres, sqlite
from tests.swarm_ledger.test_ledger_hook import BOSS, NAME, PEER, routed_ledger

FORBIDDEN = "unrelated-history-must-stay-in-database"


@pytest.fixture(autouse=True)
def current_front_door(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger.repository import gate_read

    monkeypatch.setattr(gate_read, "lead", lambda slug: BOSS)


@pytest.fixture
def stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[object, str]:
    address = os.environ.get("LEDGER_TEST_POSTGRES_URL", "")
    if address:
        repository = postgres.PostgresLedgerRepository(address)
        repository.migrate()
        monkeypatch.setenv(postgres.URL, address)
        directory: object = postgres.Database(address)
    else:
        monkeypatch.delenv(postgres.URL, raising=False)
        repository = sqlite.SQLiteLedgerRepository(tmp_path / sqlite.DATABASE)
        directory = tmp_path
    slug = f"gate-{uuid.uuid4().hex[:12]}"
    state = routed_ledger()
    state["_meta"]["rev"] = 11
    state["policy"] = {"require_handled_to_stop": True}
    state["_meta"]["members"][NAME]["tools_since_progress"] = 7
    state["_meta"]["members"][PEER]["progress"] = FORBIDDEN * 100
    state["_meta"]["events"][0]["text"] = FORBIDDEN * 100
    repository.import_document(slug, state)
    monkeypatch.setattr(ledger_hook, "LEDGER_DIR", tmp_path)
    monkeypatch.setattr(storage, "store", lambda unused: directory)
    return directory, slug


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_gate_does_not_decode_handled_events_or_other_members_progress(
    stored: tuple[object, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    directory, slug = stored
    monkeypatch.setattr(storage, "store", lambda unused: directory)
    loads = json.loads

    def bounded(value: Any, *args: Any, **kwargs: Any) -> Any:
        assert FORBIDDEN not in value, "the prompt gate materialized unrelated history"
        return loads(value, *args, **kwargs)

    monkeypatch.setattr(json, "loads", bounded)
    state = ledger_hook.gate_state(slug, NAME)

    assert state is not None
    members = state["_meta"]["members"]
    assert list(members) == [NAME, BOSS, PEER]
    assert members[NAME]["tools_since_progress"] == 7
    assert members[BOSS] == {"role": "orchestrator", "claims": []}
    assert members[PEER] == {"role": "member", "claims": ["tasks/t3"]}
    assert all(event["rev"] > 1 and event["by"] == "operator" for event in state["_meta"]["events"])
    original = routed_ledger()
    assert ledger_gate.unhandled_for(state["_meta"], NAME, state["tasks"]) == ledger_gate.unhandled_for(
        original["_meta"], NAME, original["tasks"]
    )
    assert any(event["kind"] == "sync requested" for event in ledger_gate.unhandled_for(state["_meta"], NAME))
    assert state["policy"] == {"require_handled_to_stop": True}


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_gate_projection_matches_routing_for_every_member(stored: tuple[object, str]) -> None:
    directory, slug = stored
    original = routed_ledger()
    original["_meta"]["events"][0]["text"] = FORBIDDEN * 100
    for name in (NAME, BOSS, PEER):
        state = storage.read_gate(directory, slug, name)
        assert state is not None
        assert ledger_gate.unhandled_for(state["_meta"], name, original["tasks"]) == ledger_gate.unhandled_for(
            original["_meta"], name, original["tasks"]
        )


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_gate_projection_reads_new_orders_and_acknowledgements_without_a_cache(
    stored: tuple[object, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    directory, slug = stored
    monkeypatch.setattr(storage, "store", lambda unused: directory)
    state = storage.read_gate(directory, slug, NAME)
    assert state is not None
    source = routed_ledger()
    source["_meta"]["rev"] = 12
    source["_meta"]["members"][NAME]["handled_rev"] = 11
    source["_meta"]["events"].append({"rev": 12, "by": "operator", "kind": "sync requested", "target": "chat"})
    if isinstance(directory, Path):
        repository = sqlite.SQLiteLedgerRepository(directory / sqlite.DATABASE)
    else:
        repository = postgres.PostgresLedgerRepository(os.environ["LEDGER_TEST_POSTGRES_URL"])
    repository.import_document(slug, source, replace=True)

    fresh = storage.read_gate(directory, slug, NAME)

    assert fresh is not None
    assert fresh["_meta"]["members"][NAME]["handled_rev"] == 11
    assert [event["rev"] for event in fresh["_meta"]["events"]] == [12]
    assert storage.read_gate(directory, slug, "absent") is None
    assert storage.read_gate(directory, "absent-ledger", NAME) is None


class _CountRows:
    def __init__(self, connection: Any, transferred: list[int]) -> None:
        self.connection = connection
        self.transferred = transferred

    def __enter__(self) -> "_CountRows":
        self.connection.__enter__()
        return self

    def __exit__(
        self, kind: type[BaseException] | None, value: BaseException | None, trace: TracebackType | None
    ) -> Any:
        return self.connection.__exit__(kind, value, trace)

    def execute(self, sql: str, parameters: tuple[Any, ...] = ()) -> Any:
        cursor = self.connection.execute(sql, parameters)
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            found = list(cursor)
            self.transferred[0] += len(found)
            return found
        return cursor


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_gate_projection_bounds_transferred_rows_for_a_large_crew(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = routed_ledger()
    state["_meta"]["rev"] = 11
    members = state["_meta"]["members"]
    for number in range(10, 210):
        members[naming.build("engineer", "abcdef", number)] = {"role": "member", "claims": []}
    cast(Any, storage.build(tmp_path / storage.DATABASE)).import_document("gate-transfer", state)
    monkeypatch.setattr(storage, "store", lambda unused: tmp_path)
    original = cast(Any, sqlite).read_only
    transferred = [0]

    @contextmanager
    def measured(directory: object) -> Iterator[Any]:
        with original(directory) as connection:
            yield _CountRows(connection, transferred)

    monkeypatch.setattr(sqlite, "read_only", measured)
    found = storage.read_gate(tmp_path, "gate-transfer", NAME)

    assert found is not None
    assert list(found["_meta"]["members"]) == [NAME, BOSS, PEER]
    assert transferred[0] <= 45


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_gate_projection_preserves_nested_legacy_claims(stored: tuple[object, str]) -> None:
    directory, slug = stored
    state = routed_ledger()
    state["_meta"]["rev"] = 11
    state["_meta"]["members"][PEER]["claims"] = {"tasks/t3": {"held": True}}
    if isinstance(directory, Path):
        repository = cast(Any, storage.build(directory / storage.DATABASE))
    else:
        repository = postgres.PostgresLedgerRepository(os.environ["LEDGER_TEST_POSTGRES_URL"])
    repository.import_document(slug, state, replace=True)

    found = storage.read_gate(directory, slug, NAME)

    assert found is not None
    assert found["_meta"]["members"][PEER] == {"role": "member", "claims": {"tasks/t3": {"held": True}}}
    assert ledger_gate.unhandled_for(found["_meta"], PEER, state["tasks"]) == ledger_gate.unhandled_for(
        state["_meta"], PEER, state["tasks"]
    )
