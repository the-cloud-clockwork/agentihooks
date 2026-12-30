from typing import Any

import pytest

from scripts import seat_priority as p
from scripts.swarm import master_launch
from scripts.swarm.store import MASTER, AgentRecord, SwarmError
from scripts.swarm.tick import SpawnError
from scripts.tick.steps import masters
from tests.swarm.test_cli import env
from tests.swarm.test_master_launch import gone_master, up

_fixtures = (env, up)
pytestmark = pytest.mark.feature("one-kept-place-per-waiting-seat")
RESOURCES = ("hive:root", "swarm:sw", "slots:claude:probe")


def waiting(store: Any, name: str, *, owner: str = "", slug: str = "sw") -> p.Request:
    request = p.Request(f"{slug}/{name}", MASTER, owner=owner)
    for resource in RESOURCES:
        p.remember(store.redis, resource, request, "no room")
    return request


def kept(store: Any, request: p.Request) -> bool:
    return any(store.redis.hexists(p.key(resource), request.identity) for resource in RESOURCES)


@pytest.mark.parametrize("route", ["new", "resume", "recover", "tick"])
@pytest.mark.feature("one-kept-place-per-waiting-seat")
def test_seating_the_front_door_clears_earlier_attempts_only(up: Any, route: str) -> None:
    store, _, runtime = up
    old = gone_master(store)
    previous = waiting(store, old)
    stable = waiting(store, old, owner="sw/master")
    other_name = gone_master(store, seat="master-2@sw", task="master-2")
    other = waiting(store, other_name)
    foreign = waiting(store, old, slug="elsewhere")
    if route == "new":
        master_launch._new(store, "sw", runtime, 100, False)
    elif route == "resume":
        previous_master = master_launch.Previous(AgentRecord(old, MASTER, MASTER, seat="master@sw"), 10)
        master_launch._resume(store, "sw", runtime, 100, previous_master)
    elif route == "recover":
        runtime.live.add(store.next_name("sw", MASTER, 100))
        masters._recover_master("sw", store.config("sw"), store, runtime, 100)
    else:
        masters._launch_master("sw", store.config("sw"), store, runtime, 100, False)
    assert not kept(store, previous)
    assert not kept(store, stable)
    assert kept(store, other)
    assert kept(store, foreign)


@pytest.mark.parametrize("uncertain", [False, True])
@pytest.mark.feature("one-kept-place-per-waiting-seat")
def test_only_a_definitively_refused_master_drops_its_wait(
    up: Any, monkeypatch: pytest.MonkeyPatch, uncertain: bool
) -> None:
    store, _, runtime = up
    requests = []

    def refuse(config: Any, lane: str, name: str, task: dict[str, Any]) -> None:
        requests.append(waiting(store, name))
        if uncertain:
            runtime.live.add(name)
        raise SpawnError("launch refused", "ambiguous" if uncertain else "unavailable")

    monkeypatch.setattr(runtime, "spawn", refuse)
    with pytest.raises(SwarmError):
        master_launch._new(store, "sw", runtime, 100, False)
    assert kept(store, requests[0]) is uncertain


@pytest.mark.feature("one-kept-place-per-waiting-seat")
def test_tick_final_refusal_clears_the_failed_attempt(up: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _, runtime = up
    requests = []

    def refuse(config: Any, lane: str, name: str, task: dict[str, Any]) -> None:
        requests.append(waiting(store, name))
        raise SpawnError("no room", "unavailable")

    monkeypatch.setattr(runtime, "spawn", refuse)
    masters._launch_master("sw", store.config("sw"), store, runtime, 100, False)
    assert not kept(store, requests[0])


@pytest.mark.feature("one-kept-place-per-waiting-seat")
def test_old_cleanup_keeps_the_successor_wait(up: Any) -> None:
    from scripts.swarm import swarm_priority

    store, _, _ = up
    old = gone_master(store)
    successor = store.next_name("sw", MASTER, 100)
    record = AgentRecord(successor, MASTER, MASTER, seat="master@sw", started_at=100)
    store.put_agent("sw", record)
    store.seats.occupy("master@sw", successor, 100)
    request = waiting(store, successor, owner="sw/master")
    previous = AgentRecord(old, MASTER, MASTER, seat="master@sw", started_at=10)
    swarm_priority.master_settled(store, "sw", previous, seated=True)
    swarm_priority.master_settled(store, "sw", previous, seated=False)
    assert kept(store, request)


@pytest.mark.parametrize("uncertain", [False, True])
@pytest.mark.feature("one-kept-place-per-waiting-seat")
def test_resume_refusal_clears_only_a_definitively_ended_attempt(
    up: Any, monkeypatch: pytest.MonkeyPatch, uncertain: bool
) -> None:
    store, _, runtime = up
    old = gone_master(store)
    request = waiting(store, old)
    stable = waiting(store, old, owner="sw/master")

    def refuse(config: Any, agent: AgentRecord, text: str) -> None:
        if uncertain:
            runtime.live.add(agent.name)
        raise SpawnError("resume refused", "ambiguous" if uncertain else "unavailable")

    monkeypatch.setattr(runtime, "resume", refuse)
    previous = master_launch.Previous(AgentRecord(old, MASTER, MASTER, seat="master@sw"), 10)
    with pytest.raises(SpawnError):
        master_launch._resume(store, "sw", runtime, 100, previous)
    assert kept(store, request) is uncertain
    assert kept(store, stable) is uncertain


@pytest.mark.feature("one-kept-place-per-waiting-seat")
def test_the_fresh_check_rejects_reserving_every_free_place(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from scripts.feature_checks.registered import one_kept_place_per_waiting_seat as probe
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["one-kept-place-per-waiting-seat"]()
    decide = p.decide
    monkeypatch.setattr(p, "decide", lambda request, room: decide(request, replace(room, limit=1, taken=0)))
    assert not probe.check()
