import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import ledger_gate, ledger_hook, storage
from scripts.swarm_ledger.repository import postgres, sqlite
from tests.swarm_ledger.test_ledger_hook import BOSS, NAME, PEER, routed_ledger

FORBIDDEN = "unrelated-history-must-stay-in-database"


@pytest.fixture(params=("sqlite", "postgres"))
def stored(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[object, str]:
    address = os.environ.get("LEDGER_TEST_POSTGRES_URL", "")
    if request.param == "postgres":
        if not address:
            pytest.skip("the ledger writer workflow supplies Postgres")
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
    source["_meta"]["members"][NAME]["handled_rev"] = 11
    source["_meta"]["events"].append({"rev": 12, "by": "operator", "kind": "sync requested", "target": "chat"})
    if isinstance(directory, Path):
        repository = sqlite.SQLiteLedgerRepository(directory / sqlite.DATABASE)
    else:
        repository = postgres.PostgresLedgerRepository(os.environ["LEDGER_TEST_POSTGRES_URL"])
    repository.import_document(slug, source)

    fresh = storage.read_gate(directory, slug, NAME)

    assert fresh is not None
    assert fresh["_meta"]["members"][NAME]["handled_rev"] == 11
    assert [event["rev"] for event in fresh["_meta"]["events"]] == [12]
    assert storage.read_gate(directory, slug, "absent") is None
    assert storage.read_gate(directory, "absent-ledger", NAME) is None
