"""A revive asked on a host that does not lead the swarm reaches the leading controller and gives one master."""

import json
import socket
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import commands, controller, fresh_proof, idle, lease
from scripts.swarm.health import night_watch
from scripts.swarm.store import SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_v2 import revive_requests, slave_seats
from scripts.tick.adapters.coordination import StoreCoordination
from scripts.tick.steps import agents as agent_steps
from scripts.tick.steps import masters as master_steps

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT = f"master@{SLUG}"
HERE = "root"
LEADER = "cluster"
START_MS = 10_000_000


class Runtime:
    """A runtime where the named sessions are live."""

    def __init__(self, *live: str) -> None:
        self.live = set(live)

    def live_names(self) -> set[str]:
        return set(self.live)


@pytest.fixture
def swarm(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    from scripts.swarm import seat_crons
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    store.put_agent(SLUG, AgentRecord("sw-slave-1", SLAVE, SLAVE, seat=f"slave@{SLUG}", state="working"))
    store.seats.occupy(f"slave@{SLUG}", "sw-slave-1", at=1)
    monkeypatch.setattr(commands, "hive_id", lambda: HERE)
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)
    monkeypatch.setattr(seat_crons, "on_slave_retired", lambda *args: None)
    return store


@pytest.fixture
def respawns(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The master seats respawned, each held by a live master from then on."""
    calls: list[str] = []

    def respawn_seat(slug: str, store: RedisStore, runtime: Runtime, seat: str, *rest: Any) -> list[str]:
        calls.append(seat)
        name = f"sw-{seat}-{len(calls)}"
        store.put_agent(slug, AgentRecord(name, "master", seat, seat=f"{seat}@{slug}", state="working"))
        store.seats.occupy(f"{seat}@{slug}", name, at=1)
        runtime.live.add(name)
        return [f"spawned master {name}"]

    monkeypatch.setattr(master_steps, "respawn_seat", respawn_seat)
    return calls


def led_elsewhere(store: RedisStore) -> lease.Lease:
    """Record the other host as the controller of the swarm and give it the lease."""
    client: Any = store.redis
    client.set(store.key(SLUG, "controller-host"), LEADER)
    held = lease.acquire(store, SLUG, LEADER)
    assert held is not None
    return held


def ask(store: RedisStore, now_ms: int = START_MS, caller: str = "sw-slave-1", seat: str | None = None) -> list[str]:
    return slave_seats.revive_command(store, SLUG, caller, seat, now_ms, Runtime())


def leader_pass(store: RedisStore, runtime: Runtime, now_ms: int) -> list[str]:
    return slave_seats.run(SLUG, store.config(SLUG), store, runtime, {}, now_ms, SimpleNamespace())


@pytest.mark.feature("master-revive-handed-to-controller")
def test_a_revive_on_another_host_leads_to_one_respawn_by_the_leading_controller(
    swarm: RedisStore, respawns: list[str]
) -> None:
    held = led_elsewhere(swarm)
    [answer] = ask(swarm)
    assert LEADER in answer and FRONT in answer and "tick lock" not in answer
    assert respawns == []
    runtime = Runtime("sw-slave-1")
    assert "spawned master sw-master-1" in leader_pass(swarm, runtime, START_MS + 1)
    assert respawns == ["master"]
    assert night_watch.read(swarm, SLUG)["respawns"] == [START_MS + 1]
    leader_pass(swarm, runtime, START_MS + slave_seats.REVIVE_WINDOW_MS)
    assert respawns == ["master"]
    assert lease.current(swarm, SLUG) == held


@pytest.mark.feature("master-revive-handed-to-controller")
def test_two_requests_give_one_master(swarm: RedisStore, respawns: list[str]) -> None:
    led_elsewhere(swarm)
    assert ask(swarm) == ask(swarm, START_MS + 1, "operator")
    runtime = Runtime("sw-slave-1")
    leader_pass(swarm, runtime, START_MS + 2)
    leader_pass(swarm, runtime, START_MS + 3)
    assert respawns == ["master"]
    assert ask(swarm, START_MS + 4) == [
        slave_seats.REVIVE_WAITS.format(master=FRONT, at=slave_seats.clock(START_MS + 2 + night_watch.REVIVE_GAP_MS))
    ]
    leader_pass(swarm, runtime, START_MS + 2 + night_watch.REVIVE_GAP_MS)
    assert respawns == ["master"]


@pytest.mark.feature("master-revive-handed-to-controller")
def test_the_operator_hands_over_a_numbered_seat_with_no_live_slave(swarm: RedisStore, respawns: list[str]) -> None:
    from scripts.swarm_v2 import masters

    masters.MasterSeats(swarm.redis).set_count(SLUG, 2)
    led_elsewhere(swarm)
    [answer] = ask(swarm, caller="operator", seat="master-2")
    assert f"master-2@{SLUG}" in answer
    leader_pass(swarm, Runtime(), START_MS + 1)
    assert respawns == ["master-2"]


@pytest.mark.feature("master-revive-handed-to-controller")
def test_a_spent_budget_is_named_and_hands_nothing_over(swarm: RedisStore, respawns: list[str]) -> None:
    led_elsewhere(swarm)
    client: Any = swarm.redis
    client.set(swarm.key(SLUG, night_watch.KEY), json.dumps({"respawns": [START_MS - 1]}))
    until = START_MS - 1 + night_watch.REVIVE_GAP_MS
    assert ask(swarm) == [slave_seats.REVIVE_WAITS.format(master=FRONT, at=slave_seats.clock(until))]
    leader_pass(swarm, Runtime(), until)
    assert respawns == []


@pytest.mark.feature("master-revive-handed-to-controller")
@pytest.mark.parametrize("state", ["stopping", "stopped"])
def test_a_stopping_swarm_hands_nothing_over(swarm: RedisStore, respawns: list[str], state: str) -> None:
    led_elsewhere(swarm)
    swarm.update(SLUG, state=state)
    assert ask(swarm) == [slave_seats.REVIVE_NOT_RUN.format(master=FRONT)]
    swarm.update(SLUG, state="running")
    leader_pass(swarm, Runtime(), START_MS + 1)
    assert respawns == []


@pytest.mark.feature("master-revive-handed-to-controller")
def test_a_caller_that_may_not_revive_hands_nothing_over(swarm: RedisStore, respawns: list[str]) -> None:
    led_elsewhere(swarm)
    swarm.put_agent(SLUG, AgentRecord("sw-eng-1", "eng", "t1", state="working"))
    with pytest.raises(SwarmError, match=slave_seats.REVIVE_REFUSED):
        ask(swarm, caller="sw-eng-1")
    leader_pass(swarm, Runtime(), START_MS + 1)
    assert respawns == []


@pytest.mark.feature("master-revive-handed-to-controller")
def test_a_request_for_a_seat_a_live_master_holds_spends_no_respawn(swarm: RedisStore, respawns: list[str]) -> None:
    led_elsewhere(swarm)
    ask(swarm)
    swarm.put_agent(SLUG, AgentRecord("sw-master-9", "master", "master", seat=FRONT, state="working"))
    swarm.seats.occupy(FRONT, "sw-master-9", at=1)
    actions = leader_pass(swarm, Runtime("sw-slave-1", "sw-master-9"), START_MS + 1)
    assert slave_seats.REVIVE_EMPTY.format(master=FRONT) in actions
    assert respawns == [] and night_watch.read(swarm, SLUG) == {}


@pytest.mark.feature("master-revive-handed-to-controller")
def test_a_request_for_a_seat_kept_for_the_operator_spends_no_respawn(swarm: RedisStore, respawns: list[str]) -> None:
    led_elsewhere(swarm)
    ask(swarm)
    swarm.put_agent(SLUG, AgentRecord("sw-master-9", "master", "master", seat=FRONT, state="finished"))
    idle.prompted(swarm.redis, SLUG, "sw-master-9", START_MS)
    actions = leader_pass(swarm, Runtime("sw-slave-1", "sw-master-9"), START_MS + 1)
    assert slave_seats.REVIVE_EMPTY.format(master=FRONT) in actions
    assert respawns == [] and night_watch.read(swarm, SLUG) == {}


@pytest.mark.feature("retiring-master-seat-not-down")
def test_a_retiring_seat_is_not_handed_over_and_a_request_that_waited_is_not_served(
    swarm: RedisStore, respawns: list[str]
) -> None:
    from scripts.swarm_v2 import master_scale, masters

    client: Any = swarm.redis
    seats, retiring = masters.MasterSeats(client), f"master-2@{SLUG}"
    seats.set_count(SLUG, 2)
    led_elsewhere(swarm)
    ask(swarm, caller="operator", seat="master-2")
    client.hset(seats.key(SLUG), master_scale.RETIRING, json.dumps({retiring: [START_MS, "ask"]}))
    answer = f"master seat {retiring} is retiring as the swarm shrinks, so it is not revived"
    assert answer in leader_pass(swarm, Runtime("sw-slave-1"), START_MS + 1)
    assert ask(swarm, caller="operator", seat="master-2") == [answer]
    assert revive_requests.take(swarm, SLUG, START_MS + 2) == []
    assert respawns == [] and night_watch.read(swarm, SLUG) == {}


@pytest.mark.feature("slave-revives-master")
def test_a_revive_on_the_leading_host_respawns_at_once(
    swarm: RedisStore, respawns: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    led_here(swarm, monkeypatch)
    assert ask(swarm) == ["spawned master sw-master-1"]
    assert respawns == ["master"]
    assert revive_requests.take(swarm, SLUG, START_MS) == []


def led_here(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> lease.Lease:
    """Give this host the lease of the swarm and let its revives act through the store's own locks."""
    client: Any = store.redis
    client.set(store.key(SLUG, "controller-host"), HERE)
    held = lease.acquire(store, SLUG, HERE)
    assert held is not None
    tools = SimpleNamespace(
        runtime=SimpleNamespace(fence=lambda held, deployment, deadline: Runtime()),
        coordination=StoreCoordination(store, SLUG, HERE),
    )
    monkeypatch.setattr(master_steps, "_master_tools", lambda *args: tools)
    return held


@pytest.fixture
def running_pass(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """A tick pass of this host that holds the tick lock; calling it ends the pass."""
    token = controller.take_tick_lock(swarm, SLUG, led_here(swarm, monkeypatch), 60_000, "a running pass")
    assert token is not None
    return lambda: controller.release_tick_lock(swarm, SLUG, token)


@pytest.mark.feature("woken-slave-revive-lock")
def test_a_revive_refused_by_the_running_pass_is_served_by_the_next_with_no_grace(
    swarm: RedisStore, respawns: list[str], running_pass: Callable[[], None]
) -> None:
    [answer] = ask(swarm)
    assert FRONT in answer and "next pass" in answer
    assert respawns == []
    running_pass()
    runtime = Runtime("sw-slave-1")
    assert "spawned master sw-master-1" in leader_pass(swarm, runtime, START_MS + 1)
    leader_pass(swarm, runtime, START_MS + 2)
    assert respawns == ["master"]
    assert night_watch.read(swarm, SLUG)["respawns"] == [START_MS + 1]


@pytest.mark.feature("woken-slave-revive-lock")
def test_a_revive_refused_by_the_running_pass_ends_the_wait_for_the_next(
    swarm: RedisStore, naps: list[float], running_pass: Callable[[], None]
) -> None:
    ask(swarm)
    controller._cadence_wait(0.0, swarm, [SLUG], set())
    assert naps == []


@pytest.mark.feature("woken-slave-revive-lock")
def test_a_waiting_revive_and_the_two_minute_fallback_give_one_master(
    swarm: RedisStore, respawns: list[str], running_pass: Callable[[], None]
) -> None:
    runtime = Runtime("sw-slave-1")
    leader_pass(swarm, runtime, START_MS)
    ask(swarm, START_MS + 1)
    running_pass()
    leader_pass(swarm, runtime, START_MS + slave_seats.REVIVE_GRACE_MS)
    assert respawns == ["master"]
    assert revive_requests.take(swarm, SLUG, START_MS + slave_seats.REVIVE_GRACE_MS) == []


@pytest.mark.feature("woken-slave-revive-lock")
def test_a_refused_revive_with_a_spent_budget_or_a_stopping_swarm_leaves_nothing_waiting(
    swarm: RedisStore, running_pass: Callable[[], None]
) -> None:
    client: Any = swarm.redis
    client.set(swarm.key(SLUG, night_watch.KEY), json.dumps({"respawns": [START_MS - 1]}))
    until = slave_seats.clock(START_MS - 1 + night_watch.REVIVE_GAP_MS)
    assert ask(swarm) == [slave_seats.REVIVE_WAITS.format(master=FRONT, at=until)]
    client.delete(swarm.key(SLUG, night_watch.KEY))
    swarm.update(SLUG, state="stopping")
    assert ask(swarm) == [f"master seat {FRONT} was not revived: the swarm is stopping"]
    assert revive_requests.take(swarm, SLUG, START_MS) == []


@pytest.fixture
def naps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The naps of a controller wait on a stopped clock, which starts 60 seconds before the next pass is due."""
    taken: list[float] = []
    monkeypatch.setenv("AGENTIHOOKS_CONTROLLER_TICK_SECONDS", "60")
    monkeypatch.setattr(controller, "monotonic", lambda: 0.0)
    monkeypatch.setattr(controller, "scheduled_wait", taken.append)
    return taken


@pytest.mark.feature("master-revive-handed-to-controller")
def test_a_request_ends_one_wait_between_passes(
    swarm: RedisStore, naps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    led_elsewhere(swarm)
    seen: set[tuple[str, str, str]] = set()

    def nap(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 2:
            ask(swarm)

    monkeypatch.setattr(controller, "scheduled_wait", nap)
    controller._cadence_wait(0.0, swarm, [SLUG], seen)
    assert naps == [controller.REVIVE_CHECK_S] * 2
    naps.clear()
    monkeypatch.setattr(controller, "scheduled_wait", naps.append)
    controller._cadence_wait(0.0, swarm, [SLUG], seen)
    assert sum(naps) == 60


@pytest.mark.feature("master-revive-handed-to-controller")
def test_a_request_in_a_swarm_the_pass_did_not_tick_ends_no_wait(swarm: RedisStore, naps: list[float]) -> None:
    led_elsewhere(swarm)
    ask(swarm)
    controller._cadence_wait(0.0, swarm, [], set())
    assert naps == [60.0]
    naps.clear()
    controller._cadence_wait(0.0, swarm, ["other"], set())
    assert sum(naps) == 60


@pytest.mark.feature("master-revive-handed-to-controller")
def test_a_store_that_cannot_answer_leaves_the_wait_running(
    swarm: RedisStore, naps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage import errors

    def refused(*args: Any) -> bool:
        raise errors.StoreGone("refused")

    monkeypatch.setattr(revive_requests, "fresh", refused)
    controller._cadence_wait(0.0, swarm, [SLUG], set())
    assert sum(naps) == 60


@pytest.mark.feature("master-revive-handed-to-controller")
def test_the_pass_loop_starts_the_next_pass_on_a_request(
    swarm: RedisStore, naps: list[float], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.gates import intent
    from scripts.swarm import redis_grace

    class Ended(Exception):
        """Raised by the second pass to leave the loop."""

    led_elsewhere(swarm)
    passes: list[int] = []

    def tick_once(store: RedisStore, service: object) -> dict[str, list[str]]:
        passes.append(1)
        if len(passes) == 2:
            raise Ended
        ask(store)
        return {SLUG: []}

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(intent, "keep_judging", lambda: None)
    monkeypatch.setattr(controller, "tick_once", tick_once)
    proofs: Any = SimpleNamespace(run=lambda *args: None)
    with pytest.raises(Ended):
        controller._passes(swarm, None, proofs, False, redis_grace.Outage(30, lambda: 0.0))
    assert len(passes) == 2 and naps == []


@pytest.mark.feature("master-revive-handed-to-controller")
def test_a_request_older_than_the_revive_window_is_dropped(swarm: RedisStore, respawns: list[str]) -> None:
    led_elsewhere(swarm)
    ask(swarm)
    assert revive_requests.KEPT_MS == slave_seats.REVIVE_WINDOW_MS
    leader_pass(swarm, Runtime(), START_MS + revive_requests.KEPT_MS)
    assert respawns == []
    assert revive_requests.take(swarm, SLUG, START_MS) == []


@pytest.mark.feature("master-revive-handed-to-controller")
def test_the_leader_is_named_from_the_live_lease_once_its_host_mark_lapsed(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert lease.led_elsewhere(swarm, SLUG) == ""
    held = led_elsewhere(swarm)
    client: Any = swarm.redis
    client.delete(swarm.key(SLUG, "controller-host"))
    assert lease.led_elsewhere(swarm, SLUG) == LEADER
    monkeypatch.setattr(commands, "hive_id", lambda: LEADER)
    assert lease.led_elsewhere(swarm, SLUG) == ""
    monkeypatch.setattr(commands, "hive_id", lambda: HERE)
    assert lease.release(swarm, SLUG, held)
    assert lease.acquire(swarm, SLUG, socket.gethostname()) is not None
    assert lease.led_elsewhere(swarm, SLUG) == ""


@pytest.mark.feature("master-revive-handed-to-controller")
def test_a_new_request_replaces_an_old_one_nobody_served(swarm: RedisStore, respawns: list[str]) -> None:
    led_elsewhere(swarm)
    ask(swarm)
    later = START_MS + revive_requests.KEPT_MS
    ask(swarm, later)
    leader_pass(swarm, Runtime(), later + 1)
    assert respawns == ["master"]


@pytest.mark.feature("master-revive-handed-to-controller")
def test_only_the_waiting_requests_are_remembered(swarm: RedisStore) -> None:
    led_elsewhere(swarm)
    seen: set[tuple[str, str, str]] = set()
    ask(swarm)
    assert revive_requests.fresh(swarm, [SLUG], seen) and not revive_requests.fresh(swarm, [SLUG], seen)
    revive_requests.take(swarm, SLUG, START_MS)
    assert not revive_requests.fresh(swarm, [SLUG], seen) and seen == set()


@pytest.mark.feature("master-revive-handed-to-controller")
@pytest.mark.parametrize("fault", ["", "led here", "unstored", "unserved", "kept", "unbudgeted"])
def test_the_registered_check_fails_once_a_part_of_the_hand_over_is_gone(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    def keep(store: Any, slug: str, now_ms: int) -> list[str]:
        return sorted(store.redis.hgetall(store.key(slug, revive_requests.KEY)))

    def nothing(*_given: Any) -> Any:
        return []

    if fault == "led here":
        monkeypatch.setattr(lease, "led_elsewhere", lambda *_given: "")
    elif fault == "unstored":
        monkeypatch.setattr(revive_requests, "ask", nothing)
    elif fault == "unserved":
        monkeypatch.setattr(slave_seats, "_serve_requests", nothing)
    elif fault == "kept":
        monkeypatch.setattr(revive_requests, "take", keep)
    elif fault:
        monkeypatch.setattr(night_watch, "take_respawn", lambda *_given: 0)

    assert fresh_proof._observe("master-revive-elsewhere") is not bool(fault)


@pytest.mark.feature("reap-finished-and-left-over-first")
@pytest.mark.parametrize("fault", ["", "finished late", "left over forgotten"])
def test_the_registered_check_fails_once_the_reap_order_is_gone(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    judge_all = agent_steps._judge_all

    def forgetting(judging: Any, *given: Any) -> list[str]:
        agent_steps._LEFT[judging.slug].clear()
        return judge_all(judging, *given)

    if fault == "finished late":
        monkeypatch.setattr(agent_steps, "_still_running", lambda *_given: [])
    elif fault:
        monkeypatch.setattr(agent_steps, "_judge_all", forgetting)

    assert fresh_proof._observe("master-revive-elsewhere") is not bool(fault)
