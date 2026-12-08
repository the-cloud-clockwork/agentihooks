"""The handoff transfers tick step runs in the close group under its handoff binding feature and binds each attached
successor its seat still holds: live when the runtime lists it, absent when it does not."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.swarm import tick as tick_module
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick import engine
from scripts.tick.steps import agents
from tests.handoff.transfer_rows import DAY, DOC, NOW, put_row

pytestmark = pytest.mark.unit


def _attached(store: RedisStore, number: int) -> dict[str, Any]:
    old = AgentRecord(f"sw-eng-{number}", "eng", f"t{number}", seat=f"eng-{number}@sw", state="finished")
    store.seats.occupy(old.seat, old.name, 1)
    row = transfers.record(store, "sw", old, "recycle", DOC, 30)
    new = replace(old, name=f"sw-eng-{number}0", state="working", launched_at=40)
    store.put_agent("sw", new)
    store.seats.occupy(new.seat, new.name, 2)
    transfers.attach(store, "sw", new)
    return row


@pytest.mark.feature("swarm-handoff-binding")
def test_handoff_transfers() -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    listed, missing = _attached(store, 1), _attached(store, 2)
    state = {"store": store, "slug": "sw", "runtime": SimpleNamespace(live_names=lambda: {"sw-eng-10"})}

    found = {step.name: step for step in engine.group_steps("close")}["handoff transfers"]
    assert found.feature == "swarm-handoff-binding"
    agents._transfers(tick_module, state.__getitem__)

    assert transfers.get(store, "sw", listed["id"])["binding"]["state"] == "live"
    assert transfers.get(store, "sw", missing["id"])["binding"]["state"] == "absent"


def _store() -> RedisStore:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    return store


def _pass(store: RedisStore) -> None:
    state = {"store": store, "slug": "sw", "runtime": SimpleNamespace(live_names=set)}
    agents._transfers(tick_module, state.__getitem__)


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_a_pass_keeps_pending_recent_agent_linked_and_restore_named_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store()
    monkeypatch.setattr(transfers, "now_ms", lambda: NOW)
    store.put_agent("sw", AgentRecord("sw-held-a", "eng", "t8"))
    store.put_agent("sw", AgentRecord("sw-held-b", "eng", "t8"))
    store.put_restored("sw", [{"name": "sw-gone-b", "transfer": "named"}])
    put_row(store, "pending", "pending", 1, successor="")
    put_row(store, "attached", "pending", 1)
    put_row(store, "recent", "live", NOW - DAY)
    put_row(store, "succeeded", "live", 1, successor="sw-held-b")
    put_row(store, "handed", "absent", 1, predecessor="sw-held-a")
    put_row(store, "named", "absent", 1)
    before = transfers.list_transfers(store, "sw")

    _pass(store)

    assert transfers.list_transfers(store, "sw") == before


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_a_pass_removes_a_row_whose_binding_ended_past_the_retention_window(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store()
    monkeypatch.setattr(transfers, "now_ms", lambda: NOW)
    put_row(store, "recent", "live", NOW - DAY)
    put_row(store, "ended", "absent", 1)

    _pass(store)

    assert [row["id"] for row in transfers.list_transfers(store, "sw")] == ["recent"]
