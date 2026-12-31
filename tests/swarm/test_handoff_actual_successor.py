import json
from dataclasses import replace
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.swarm import fresh_proof
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError

pytestmark = pytest.mark.feature("handoff-actual-successor")


@pytest.fixture
def attached() -> tuple[RedisStore, AgentRecord, dict[str, Any]]:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", 2, 0))
    old = AgentRecord(store.next_name("sw", "eng"), "eng", "task", seat="eng-1@sw", state="finished")
    store.put_agent("sw", old)
    original = transfers.record(store, "sw", old, "continuation", "## Next\n1. Read the task\n", 1)
    first = replace(old, name=store.next_name("sw", "eng"), state="running")
    store.put_agent("sw", first)
    store.seats.occupy(first.seat, first.name, 2)
    result = transfers.attach(store, "sw", first)
    assert result is not None
    assert result["id"] == original["id"]
    return store, first, result


@pytest.mark.feature("handoff-actual-successor")
@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("protection", ["live", "confirmed", "seat", "task", "missing"])
def test_attachment_preserves_a_successor_without_proven_release(
    attached: tuple[RedisStore, AgentRecord, dict[str, Any]], scoped: bool, protection: str
) -> None:
    store, first, original = attached
    if protection == "confirmed":
        original = transfers.confirm(store, "sw", original["id"], first, original["next"], 3)
    if protection == "missing":
        store.drop_agent("sw", first.name)
    elif protection != "live":
        store.put_agent("sw", replace(first, state="finished"))
    if protection == "task":
        assert store.claim("sw", first.task, first.name, 60000)
    if protection != "seat":
        store.seats.occupy(first.seat, "", 4)
    replacement = replace(first, name=store.next_name("sw", "eng"), seat="eng-2@sw")
    store.put_agent("sw", replacement)
    store.seats.occupy(replacement.seat, replacement.name, 5)
    assert transfers.attach(store, "sw", replacement, first.seat if scoped else "") is None
    assert transfers.get(store, "sw", original["id"]) == original


@pytest.mark.feature("handoff-actual-successor")
@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("same_seat", [False, True])
@pytest.mark.parametrize("state", ["ended", "finished"])
def test_ended_unconfirmed_successor_rebinds_to_the_working_occupant(
    attached: tuple[RedisStore, AgentRecord, dict[str, Any]], scoped: bool, same_seat: bool, state: str
) -> None:
    store, first, original = attached
    transfers.observe(store, "sw", {first.name})
    store.put_agent("sw", replace(first, state=state))
    replacement = replace(first, name=store.next_name("sw", "eng"), seat=first.seat if same_seat else "eng-2@sw")
    store.put_agent("sw", replacement)
    store.seats.occupy(first.seat, "", 4)
    store.seats.occupy(replacement.seat, replacement.name, 5)
    rebound = transfers.attach(store, "sw", replacement, first.seat if scoped else "")
    assert rebound is not None
    assert rebound["id"] == original["id"]
    assert rebound["handoff"] == original["handoff"]
    assert rebound["successor"] == replacement.name
    assert rebound["seat"] == replacement.seat
    assert rebound["generation"] == store.seats.occupant(replacement.seat).generation
    assert rebound["binding"] == {"state": "pending"}
    transfers.observe(store, "sw", {replacement.name})
    result = transfers.confirm(store, "sw", rebound["id"], replacement, rebound["next"], 6)
    assert result["binding"]["state"] == "live"
    assert result["continuity"]["by"] == replacement.name
    assert result["continuity"]["state"] == "confirmed"


@pytest.mark.feature("handoff-actual-successor")
def test_fresh_check_rejects_a_missing_attachment(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.handoff_actual_successor import holds

    assert fresh_proof.CHECKS["handoff-actual-successor"] is holds
    assert holds()
    monkeypatch.setattr(transfers, "attach", lambda *args, **kwargs: None)
    assert not holds()


@pytest.mark.feature("handoff-actual-successor")
@pytest.mark.parametrize("race", ["confirmed", "successor", "live", "seat", "task"])
def test_rebinding_preserves_a_concurrent_confirmation_or_owner(
    attached: tuple[RedisStore, AgentRecord, dict[str, Any]], monkeypatch: pytest.MonkeyPatch, race: str
) -> None:
    store, first, original = attached
    first = store.start_execution("sw", first)
    store.put_agent("sw", replace(first, state="finished"))
    replacement = replace(first, name=store.next_name("sw", "eng"), execution_id="", generation=0)
    store.put_agent("sw", replacement)
    store.seats.occupy(first.seat, replacement.name, 4)
    read = transfers.get
    changed = False
    other = store.next_name("sw", "eng")

    def concurrent_read(store: RedisStore, slug: str, transfer: str) -> dict[str, Any]:
        nonlocal changed
        row = read(store, slug, transfer)
        if not changed:
            changed = True
            if race in ("confirmed", "successor"):
                current = {**row}
                if race == "confirmed":
                    current["continuity"] = {"state": "confirmed", "by": first.name}
                else:
                    current["successor"] = other
                store.redis.hset(store.key(slug, "transfers"), transfer, json.dumps(current))
            elif race == "live":
                store.execution_registry.revive(slug, first, taken_back=True)
            elif race == "seat":
                store.seats.occupy(first.seat, first.name, 5)
            else:
                assert store.claim(slug, first.task, first.name, 60000)
        return row

    monkeypatch.setattr(transfers, "get", concurrent_read)
    try:
        result = transfers.attach(store, "sw", replacement)
    except SwarmError as error:
        assert str(error) == "The transfer changed; retry the command"
        result = None
    assert result is None
    kept = transfers.get(store, "sw", original["id"])
    assert kept["successor"] == (other if race == "successor" else first.name)
    assert kept["continuity"]["state"] == ("confirmed" if race == "confirmed" else "pending")


@pytest.mark.feature("handoff-actual-successor")
@pytest.mark.parametrize("scoped", [False, True])
def test_retired_execution_rebinds_after_its_projection_is_removed(scoped: bool) -> None:
    store = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    old = AgentRecord(store.next_name("sw", "eng"), "eng", "task", seat="eng-1@sw", state="finished")
    original = transfers.record(store, "sw", old, "continuation", "## Next\n1. Read the task\n", 1)
    first = store.start_execution("sw", replace(old, name=store.next_name("sw", "eng"), state="running"))
    store.seats.occupy(first.seat, first.name, 2)
    assert transfers.attach(store, "sw", first) is not None
    assert store.claim("sw", first.task, first.name, 60000)
    assert store.release("sw", first.task, first.name)
    assert store.drop_agent("sw", first.name, at=3)
    assert store.agents_named("sw", [first.name]) == []
    replacement = store.start_execution(
        "sw", replace(first, name=store.next_name("sw", "eng"), execution_id="", generation=0), first.execution_id
    )
    store.seats.occupy(replacement.seat, replacement.name, 4)
    rebound = transfers.attach(store, "sw", replacement, first.seat if scoped else "")
    assert rebound is not None
    assert rebound["id"] == original["id"]
    confirmed = transfers.confirm(store, "sw", rebound["id"], replacement, rebound["next"], 5)
    assert confirmed["continuity"]["by"] == replacement.name
