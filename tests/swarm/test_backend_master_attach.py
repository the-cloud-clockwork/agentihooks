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
def test_a_master_up_resume_whose_new_master_opened_a_local_session_before_raising_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from scripts.swarm.store import SwarmError

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    runtime = FakeRuntime()

    def opened(config: Any, lane: str, name: str, task: dict[str, Any]) -> None:
        monkeypatch.setattr("scripts.terminate_agent.sessions", lambda *a, **k: [SimpleNamespace(name=name)])
        raise SpawnError("the message store timed out")

    monkeypatch.setattr(runtime, "spawn", opened)
    with pytest.raises(SwarmError, match="may be running"):
        master_launch._new(store, SLUG, runtime, 5, False)
    assert [a.lane for a in store.agents(SLUG)] == [MASTER]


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
        monkeypatch.setattr(master_fill.seat_spawn, "may_live", lambda store, runtime, record, after_ms: True)
    assert fresh_proof.CHECKS["backend-master-attach"]() is not bool(fault)
