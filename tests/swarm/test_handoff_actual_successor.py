from dataclasses import replace
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.swarm import fresh_proof
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.feature("handoff-actual-successor")


@pytest.fixture
def attached() -> tuple[RedisStore, AgentRecord, dict[str, Any]]:
    store = RedisStore(fresh_proof.memory_client())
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
