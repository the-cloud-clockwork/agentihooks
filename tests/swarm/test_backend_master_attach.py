"""A master launched in seat two or up takes the handoff transfer its predecessor left, and hands it back when it never
starts."""

from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.swarm import master_launch, master_start
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import SpawnError
from scripts.swarm_v2 import master_fill
from scripts.swarm_v2.masters import MasterSeats
from tests.store_double import StoreDouble
from tests.swarm.test_tick import FakeRuntime

SLUG = "sw"
NEXT = "Read the inbox."
HANDOFF = f"## Next\n- {NEXT}\n"


@pytest.fixture
def swarm() -> Any:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    MasterSeats(store.redis).set_count(SLUG, 2)
    return store


def _left(swarm: Any, at: int, task: str = "master-2") -> dict[str, Any]:
    predecessor = AgentRecord("sw-master-0", MASTER, task, state="finished", seat=f"{task}@{SLUG}")
    return transfers.record(swarm, SLUG, predecessor, "recycle", HANDOFF, at)


def _fill(swarm: Any, runtime: Any, at: int) -> str:
    return master_fill.launch(SLUG, swarm.config(SLUG), swarm, runtime, "master-2", {"owns": [], "masters": 2}, at)


def _occupant(swarm: Any) -> AgentRecord:
    [record] = [agent for agent in swarm.agents(SLUG) if agent.seat == f"master-2@{SLUG}"]
    return record


def _confirmed(swarm: Any, transfer: str) -> dict[str, Any]:
    return transfers.confirm(swarm, SLUG, transfer, _occupant(swarm), NEXT, 900)


@pytest.mark.feature("backend-master-transfer")
def test_a_filled_backend_master_confirms_the_handoff_its_predecessor_left(swarm: Any) -> None:
    front, row, runtime = _left(swarm, 1, MASTER), _left(swarm, 2), FakeRuntime()
    _fill(swarm, runtime, 5)

    [(name, task)] = runtime.masters
    confirmed = _confirmed(swarm, row["id"])

    assert task["transfer"]["id"] == row["id"]
    assert (confirmed["successor"], confirmed["continuity"]["state"]) == (name, "confirmed")
    assert transfers.get(swarm, SLUG, front["id"]) == front


@pytest.mark.feature("backend-master-transfer")
def test_a_backend_master_takes_no_older_handoff_once_the_newest_was_taken(swarm: Any) -> None:
    older, _, runtime = _left(swarm, 1), _left(swarm, 2), FakeRuntime()
    _fill(swarm, runtime, 5)
    first = _occupant(swarm)
    runtime.live.discard(first.name)
    swarm.drop_agent(SLUG, first.name)
    _fill(swarm, runtime, 6)

    assert [bool(task["transfer"]) for _, task in runtime.masters] == [True, False]
    assert transfers.get(swarm, SLUG, older["id"])["successor"] == ""


@pytest.mark.feature("backend-master-transfer")
def test_a_failed_backend_launch_fails_its_transfer_and_the_next_launch_takes_the_retry(swarm: Any) -> None:
    row, runtime = _left(swarm, 1), FakeRuntime(fail=True)
    _fill(swarm, runtime, 5)
    runtime.fail = False
    _fill(swarm, runtime, 6)

    [(name, task)] = runtime.masters
    confirmed = _confirmed(swarm, task["transfer"]["id"])

    assert transfers.get(swarm, SLUG, row["id"])["binding"]["state"] == "absent"
    assert (confirmed["retry_of"], confirmed["successor"]) == (row["id"], name)


@pytest.mark.feature("backend-master-transfer")
@pytest.mark.parametrize("answers", [True, False])
def test_a_backend_launch_with_no_room_gives_its_transfer_back(
    swarm: Any, monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    row, runtime = _left(swarm, 1), FakeRuntime()
    taken: list[str] = []

    def refused(*_given: Any) -> None:
        taken.append(transfers.get(swarm, SLUG, row["id"])["successor"])
        raise SpawnError("no listed master hive is live: root", "unavailable")

    def unanswered() -> set[str]:
        raise OSError("herdr does not answer")

    with monkeypatch.context() as full:
        full.setattr(runtime, "spawn", refused)
        if not answers:
            full.setattr(runtime, "live_names", unanswered)
        _fill(swarm, runtime, 5)
    assert [bool(name) for name in taken] == [True]
    assert [each["successor"] for each in transfers.list_transfers(swarm, SLUG)] == [""]
    _fill(swarm, runtime, 6)

    [(name, _)] = runtime.masters
    assert _confirmed(swarm, row["id"])["successor"] == name


@pytest.mark.feature("backend-master-transfer")
def test_a_backend_master_that_may_live_keeps_its_transfer_until_it_is_retired_as_stuck(
    swarm: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, runtime = _left(swarm, 1), FakeRuntime()
    spawn: Any = runtime.spawn

    def opened(*given: Any) -> None:
        spawn(*given)
        raise SpawnError("the message store timed out")

    monkeypatch.setattr(runtime, "spawn", opened)
    _fill(swarm, runtime, 5)
    record = _occupant(swarm)
    held = transfers.get(swarm, SLUG, row["id"])
    master_fill.retire_stuck(SLUG, swarm, runtime, 5 + master_start.deadline_ms(record))

    assert (held["successor"], held["binding"]) == (record.name, {"state": "pending"})
    [failed, retry] = transfers.list_transfers(swarm, SLUG)
    assert (failed["id"], failed["binding"]["state"]) == (row["id"], "absent")
    assert (retry["retry_of"], retry["successor"]) == (row["id"], "")


@pytest.mark.feature("backend-master-transfer")
def test_a_backend_launch_drops_a_remote_session_once_a_report_after_the_call_ended_leaves_it_out(
    swarm: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """master_fill.place asks may_live with the SeatFailed it caught: the record a hive's admission grew with its
    hive, and the after_ms the store's clock gave when the launch call ended, never the tick pass's now_ms."""
    import json
    from dataclasses import replace

    from scripts.hive import reports
    from scripts.storage.errors import StoreSilent
    from scripts.swarm import lease

    monkeypatch.setattr(lease, "now_ms", lambda store: 2_000)
    swarm.redis.set(reports.key("m1"), json.dumps({"names": ["other-master"], "observed_at": 2_001}))
    runtime = FakeRuntime()

    def spawn(config: Any, lane: str, name: str, task: dict[str, Any]) -> None:
        current = next(a for a in swarm.agents(SLUG) if a.name == name)
        swarm.start_execution(SLUG, replace(current, hive="m1", runtime_target={"host_id": "m1"}, state="working"))
        raise StoreSilent("nats did not answer")

    monkeypatch.setattr(runtime, "spawn", spawn)
    with pytest.raises(master_fill.seat_spawn.SeatFailed) as caught:
        master_fill.place(SLUG, swarm.config(SLUG), swarm, runtime, "master-2", 1_000, lambda record: {})
    assert caught.value.record.name not in {a.name for a in swarm.agents(SLUG)}


@pytest.mark.feature("backend-master-transfer")
def test_a_new_master_whose_spawn_opened_a_session_on_another_hive_with_no_report_since_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """master_launch._new re-fetches its own bare record from the store before raising SeatFailed's cousin, so a
    hive the real spawn admitted it onto, before a later StoreSilent, is read from there, never hand set."""
    from dataclasses import replace

    from scripts.storage.errors import StoreSilent
    from scripts.swarm import lease
    from scripts.swarm.store import SwarmError

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    monkeypatch.setattr(lease, "now_ms", lambda store: 2_000)
    runtime = FakeRuntime()

    def opened(config: Any, lane: str, name: str, task: dict[str, Any]) -> None:
        current = next(a for a in store.agents(SLUG) if a.name == name)
        store.start_execution(SLUG, replace(current, hive="m1", runtime_target={"host_id": "m1"}, state="working"))
        raise StoreSilent("nats did not answer")

    monkeypatch.setattr(runtime, "spawn", opened)
    with pytest.raises(SwarmError, match="may be running"):
        master_launch._new(store, SLUG, runtime, 1_000, False)
    assert [a.hive for a in store.agents(SLUG) if a.lane == MASTER] == ["m1"]


@pytest.mark.feature("backend-master-transfer")
@pytest.mark.parametrize("fault", ["", "fill", "beside", "settle"])
def test_the_fresh_session_check_fails_when_a_backend_launch_drops_its_transfer(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.swarm import fresh_proof

    def untaken(*_given: Any, **_named: Any) -> None:
        return None

    if fault == "fill":
        monkeypatch.setattr(master_fill, "launch", untaken)
    if fault == "beside":
        monkeypatch.setattr(master_launch, "_beside", untaken)
    if fault == "settle":
        monkeypatch.setattr(
            master_fill.seat_spawn, "may_live", lambda store, slug, runtime, record, error, spawned, after_ms: True
        )
    assert fresh_proof.CHECKS["backend-master-attach"]() is not bool(fault)


@pytest.mark.feature("backend-master-transfer")
@pytest.mark.parametrize(
    "launch",
    ["swarm.tick", "swarm.master_launch", "swarm_v2.master_fill", "swarm_v2.slave_seats"],
)
def test_the_fresh_session_check_fails_when_a_launch_judges_a_silent_store_by_the_live_names_alone(
    monkeypatch: pytest.MonkeyPatch, launch: str
) -> None:
    """One launch path at a time decides as it did before the repair, by the live names alone: the tick's front door,
    master up's front door, a backend master and a slave."""
    from importlib import import_module

    from scripts.swarm import fresh_proof, seat_spawn

    asked: list[str] = []

    class Before:
        def __getattr__(self, name: str) -> Any:
            return getattr(seat_spawn, name)

        def may_live(self, _store: Any, _slug: str, runtime: Any, record: AgentRecord, *_given: Any) -> bool:
            asked.append(record.hive)
            return record.name in runtime.live_names()

    monkeypatch.setattr(import_module(f"scripts.{launch}"), "seat_spawn", Before())
    assert fresh_proof.CHECKS["backend-master-attach"]() is False
    assert "probe-elsewhere" in asked
