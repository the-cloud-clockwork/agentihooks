"""A slave brings its down master back first: revive window, one wake item, budgeted revive, fallback and alert."""

import argparse
import json
from dataclasses import replace
from typing import Any

import pytest

from scripts.hive import reports
from scripts.inbox.store import InboxStore
from scripts.swarm import prompt
from scripts.swarm.health import night_watch
from scripts.swarm.store import SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_v2 import master_scale, masters, slave_seats
from scripts.tick.steps import masters as master_steps

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT = f"master@{SLUG}"
SECOND = f"master-2@{SLUG}"
SLAVE_FRONT = f"slave@{SLUG}"
SLAVE_SECOND = f"slave-2@{SLUG}"
OTHER_HIVE = "other-hive"
MINUTE_MS = 60_000
START_MS = 10_000_000


class Ledger:
    """A ledger client that records the alerts raised and closed."""

    def __init__(self) -> None:
        self.raised: list[tuple[str, str, str, str | None]] = []
        self.closed: list[tuple[str, str, str]] = []

    def raise_alert(self, slug: str, source: str, text: str, item: str | None = None) -> None:
        self.raised.append((slug, source, text, item))

    def close_item_alerts(self, slug: str, item: str, outcome: str) -> None:
        self.closed.append((slug, item, outcome))


class Runtime:
    """A runtime where the named sessions are live and every retire succeeds."""

    def __init__(self, live: set[str]) -> None:
        self.live = set(live)
        self.retired: list[str] = []

    def live_names(self) -> set[str]:
        return set(self.live)

    def retire(self, agent: AgentRecord, homes: Any = ()) -> bool:
        self.retired.append(agent.name)
        self.live.discard(agent.name)
        return True


@pytest.fixture
def swarm(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    from scripts.swarm import seat_crons
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    store.put_agent(SLUG, AgentRecord("sw-slave-1", SLAVE, SLAVE, seat=SLAVE_FRONT, state="working"))
    store.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)
    monkeypatch.setattr(seat_crons, "on_slave_retired", lambda *args: None)
    return store


@pytest.fixture
def respawns(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    calls: list[tuple[str, int]] = []

    def respawn_seat(*args: Any) -> list[str]:
        seat, now_ms = args[3], args[4]
        calls.append((seat, now_ms))
        return [f"spawned master in seat {seat}"]

    monkeypatch.setattr(master_steps, "respawn_seat", respawn_seat)
    return calls


@pytest.fixture
def mail(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    from scripts.swarm import operator_email

    sent: list[tuple[str, str]] = []

    def send(subject: str, text: str, environ: dict[str, str], repo: str) -> str:
        sent.append((subject, text))
        return ""

    monkeypatch.setattr(operator_email, "send", send)
    return sent


def _pass(swarm: RedisStore, runtime: Runtime, now_ms: int, ledger: Ledger | None = None) -> list[str]:
    return slave_seats.run(SLUG, swarm.config(SLUG), swarm, runtime, {}, now_ms, ledger or Ledger())


def _names(swarm: RedisStore) -> set[str]:
    return {agent.name for agent in swarm.agents(SLUG)}


def _spend(swarm: RedisStore, seat: str, times: list[int]) -> None:
    state = night_watch.read(swarm, SLUG)
    state[night_watch.respawn_key(seat)] = times
    swarm.redis.set(swarm.key(SLUG, night_watch.KEY), json.dumps(state))


def _hold_front(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, state="working"))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)


@pytest.mark.feature("slave-survives-master-down")
def test_a_down_master_keeps_its_live_slave_inside_the_revive_window(
    swarm: RedisStore, respawns: list[tuple[str, int]]
) -> None:
    runtime = Runtime({"sw-slave-1"})
    actions = _pass(swarm, runtime, START_MS)
    assert "sw-slave-1" in _names(swarm) and runtime.retired == []
    assert slave_seats.WOKEN.format(master=FRONT, slave=SLAVE_FRONT) in actions
    assert slave_seats.down_records(swarm, SLUG)[FRONT]["since_ms"] == START_MS
    _pass(swarm, runtime, START_MS + slave_seats.REVIVE_WINDOW_MS - 1)
    assert "sw-slave-1" in _names(swarm)


@pytest.mark.feature("slave-survives-master-down")
def test_the_slave_is_retired_once_the_window_ends_with_the_alert_raised(
    swarm: RedisStore, respawns: list[tuple[str, int]], mail: list[tuple[str, str]]
) -> None:
    _spend(swarm, slave_seats.MASTER, [START_MS, START_MS + 1, START_MS + 2])
    runtime, ledger = Runtime({"sw-slave-1"}), Ledger()
    _pass(swarm, runtime, START_MS, ledger)
    _pass(swarm, runtime, START_MS + slave_seats.REVIVE_GRACE_MS, ledger)
    assert len(ledger.raised) == 1 and "sw-slave-1" in _names(swarm)
    actions = _pass(swarm, runtime, START_MS + slave_seats.REVIVE_WINDOW_MS, ledger)
    assert slave_seats.RETIRED.format(name="sw-slave-1", seat=SLAVE_FRONT) in actions
    assert "sw-slave-1" not in _names(swarm) and respawns == []


@pytest.mark.feature("slave-survives-master-down")
def test_the_window_end_without_a_raised_alert_keeps_the_slave(
    swarm: RedisStore, respawns: list[tuple[str, int]]
) -> None:
    runtime = Runtime({"sw-slave-1"})
    _pass(swarm, runtime, START_MS)
    _pass(swarm, runtime, START_MS + slave_seats.REVIVE_WINDOW_MS)
    assert "sw-slave-1" in _names(swarm)


@pytest.mark.feature("slave-survives-master-down")
def test_one_wake_item_per_down_episode_names_the_revive_command(
    swarm: RedisStore, respawns: list[tuple[str, int]]
) -> None:
    runtime = Runtime({"sw-slave-1"})
    _pass(swarm, runtime, START_MS)
    _pass(swarm, runtime, START_MS + MINUTE_MS)
    [item] = InboxStore(swarm.redis).inbox(SLAVE_FRONT)
    assert item.text == slave_seats.WAKE_ITEM.format(master=FRONT, slug=SLUG)
    assert f"agentihooks swarm {SLUG} master revive" in item.text
    _hold_front(swarm)
    runtime.live.add("sw-master-1")
    actions = _pass(swarm, runtime, START_MS + 2 * MINUTE_MS)
    assert slave_seats.MASTER_BACK.format(master=FRONT) in actions
    assert slave_seats.down_records(swarm, SLUG) == {}
    assert InboxStore(swarm.redis).inbox(SLAVE_FRONT)[0].state != "pending"
    swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, state="finished"))
    runtime.live.discard("sw-master-1")
    _pass(swarm, runtime, START_MS + 10 * MINUTE_MS)
    assert len(InboxStore(swarm.redis).inbox(SLAVE_FRONT)) == 2


@pytest.mark.feature("slave-survives-master-down")
def test_a_down_master_with_no_live_slave_opens_no_episode(swarm: RedisStore, respawns: list[tuple[str, int]]) -> None:
    runtime = Runtime(set())
    _pass(swarm, runtime, START_MS)
    assert slave_seats.down_records(swarm, SLUG) == {}
    assert InboxStore(swarm.redis).inbox(SLAVE_FRONT) == []


def _launch_front(swarm: RedisStore, age_ms: int = 5 * MINUTE_MS, **recorded: Any) -> AgentRecord:
    """The front door master launched ``age_ms`` before the first pass, holding its seat with an unfinished record."""
    launched = START_MS - age_ms
    given: dict[str, Any] = {"state": "working", "started_at": launched, "launched_at": launched, **recorded}
    agent = AgentRecord("sw-master-1", "master", "master", seat=FRONT, **given)
    swarm.put_agent(SLUG, agent)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    return agent


def _launch_on_hive(swarm: RedisStore) -> AgentRecord:
    """The front door master a hive launched five minutes before the first pass, as the execution that hive runs."""
    launched = START_MS - 5 * MINUTE_MS
    name = swarm.names.next(SLUG, "master")
    record = AgentRecord(name, "master", "master", seat=FRONT, state="working", pane_id="p1", hive=OTHER_HIVE)
    swarm.start_execution(SLUG, replace(record, started_at=launched, launched_at=launched))
    swarm.seats.occupy(FRONT, name, at=1)
    return next(agent for agent in swarm.agents(SLUG) if agent.name == name)


def _report(swarm: RedisStore, names: list[str], observed_at: int = START_MS) -> None:
    whole = {"names": names, "panes": {}, "executions": {}, "observed_at": observed_at, "started_at": 1}
    swarm.redis.set(reports.key(OTHER_HIVE), json.dumps(whole))


@pytest.mark.feature("killed-master-wakes-its-slave")
def test_a_master_killed_in_its_seat_opens_one_episode_and_wakes_its_slave_once(
    swarm: RedisStore, respawns: list[tuple[str, int]]
) -> None:
    _launch_front(swarm)
    runtime = Runtime({"sw-slave-1"})
    assert masters.held(swarm.redis, SLUG, swarm.agents(SLUG)) == {FRONT: "sw-master-1"}
    assert slave_seats.WOKEN.format(master=FRONT, slave=SLAVE_FRONT) in _pass(swarm, runtime, START_MS)
    assert slave_seats.down_records(swarm, SLUG)[FRONT]["since_ms"] == START_MS
    _pass(swarm, runtime, START_MS + MINUTE_MS)
    [item] = InboxStore(swarm.redis).inbox(SLAVE_FRONT)
    assert item.text == slave_seats.WAKE_ITEM.format(master=FRONT, slug=SLUG)
    assert respawns == [] and {"sw-slave-1", "sw-master-1"} <= _names(swarm) and runtime.retired == []
    _pass(swarm, runtime, START_MS + slave_seats.REVIVE_GRACE_MS)
    assert respawns == [(slave_seats.MASTER, START_MS + slave_seats.REVIVE_GRACE_MS)]


@pytest.mark.feature("killed-master-wakes-its-slave")
def test_a_killed_master_resumed_in_its_seat_closes_the_episode(
    swarm: RedisStore, respawns: list[tuple[str, int]]
) -> None:
    killed = _launch_front(swarm)
    runtime = Runtime({"sw-slave-1"})
    _pass(swarm, runtime, START_MS)
    swarm.put_agent(SLUG, replace(killed, launched_at=START_MS + MINUTE_MS))
    actions = _pass(swarm, runtime, START_MS + MINUTE_MS)
    assert slave_seats.MASTER_BACK.format(master=FRONT) in actions
    assert slave_seats.down_records(swarm, SLUG) == {} and respawns == []


@pytest.mark.feature("killed-master-wakes-its-slave")
@pytest.mark.parametrize(
    ("live", "age_ms", "recorded"),
    [
        pytest.param({"sw-master-1"}, 5 * MINUTE_MS, {}, id="live"),
        pytest.param(set[str](), 5 * MINUTE_MS, {"state": "starting"}, id="starting"),
        pytest.param(set[str](), 2 * MINUTE_MS - 1, {}, id="inside its start deadline"),
        pytest.param(
            set[str](),
            5 * MINUTE_MS,
            {"profile_decision": {"validation": {"deadline_ms": 10 * MINUTE_MS}}},
            id="inside its launch budget",
        ),
        pytest.param(set[str](), 0, {"started_at": 0, "launched_at": 0}, id="no launch time"),
    ],
)
def test_a_master_that_is_live_or_may_still_start_wakes_no_slave(
    swarm: RedisStore, respawns: list[tuple[str, int]], live: set[str], age_ms: int, recorded: dict[str, Any]
) -> None:
    _launch_front(swarm, age_ms, **recorded)
    _pass(swarm, Runtime({"sw-slave-1", *live}), START_MS)
    assert slave_seats.down_records(swarm, SLUG) == {}
    assert InboxStore(swarm.redis).inbox(SLAVE_FRONT) == []


@pytest.mark.feature("killed-master-wakes-its-slave")
def test_an_unreadable_process_list_makes_no_master_down(swarm: RedisStore, respawns: list[tuple[str, int]]) -> None:
    _launch_front(swarm)
    _pass(swarm, Runtime(set()), START_MS)
    assert slave_seats.down_records(swarm, SLUG) == {}


@pytest.mark.feature("killed-master-wakes-its-slave")
@pytest.mark.parametrize(
    ("names", "observed_at", "woken"),
    [
        pytest.param(["sw-slave-1"], START_MS, True, id="reported without it"),
        pytest.param(["sw-slave-1", "master"], START_MS, False, id="reported with it"),
        pytest.param([], START_MS, False, id="reported nobody"),
        pytest.param(["sw-slave-1"], START_MS - 4 * MINUTE_MS, False, id="reported before its start deadline"),
        pytest.param(None, 0, False, id="no report"),
    ],
)
def test_a_master_on_another_hive_is_down_only_by_the_word_of_that_hive(
    swarm: RedisStore, respawns: list[tuple[str, int]], names: list[str] | None, observed_at: int, woken: bool
) -> None:
    agent = _launch_on_hive(swarm)
    if names is not None:
        _report(swarm, [agent.name if name == "master" else name for name in names], observed_at)
    _pass(swarm, Runtime({"sw-slave-1"}), START_MS)
    assert (FRONT in slave_seats.down_records(swarm, SLUG)) is woken
    assert len(InboxStore(swarm.redis).inbox(SLAVE_FRONT)) == int(woken)


@pytest.mark.feature("killed-master-wakes-its-slave")
@pytest.mark.parametrize("killed", [False, True])
def test_a_master_in_another_pod_of_this_hive_is_judged_by_the_report_of_the_hive(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, killed: bool
) -> None:
    from scripts.swarm import commands, master_start

    monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", "true")
    monkeypatch.setattr(commands, "hive_id", lambda: OTHER_HIVE)
    agent = _launch_on_hive(swarm)
    _report(swarm, ["sw-slave-1"] if killed else ["sw-slave-1", agent.name])
    assert master_start.killed(swarm, agent, {"sw-slave-1"}, START_MS) is killed


@pytest.mark.feature("killed-master-wakes-its-slave")
def test_a_killed_master_asked_to_retire_wakes_no_slave(swarm: RedisStore, respawns: list[tuple[str, int]]) -> None:
    runtime = _second_seat(swarm)
    killed = AgentRecord("sw-master-2", "master", "master-2", seat=SECOND, state="working", started_at=1)
    swarm.put_agent(SLUG, killed)
    runtime.live.discard("sw-master-2")
    _ask_to_retire(swarm, {SECOND: [START_MS, "ask"]})
    _pass(swarm, runtime, START_MS)
    assert slave_seats.down_records(swarm, SLUG) == {}


@pytest.mark.feature("killed-master-wakes-its-slave")
@pytest.mark.parametrize("live", [False, True])
def test_respawn_seat_refills_a_numbered_seat_only_once_its_master_is_gone(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, live: bool
) -> None:
    from scripts.swarm_v2 import master_fill

    held: list[set[str]] = []

    def launch(*_given: Any) -> str:
        held.append(_names(swarm))
        return "spawned master sw-master-3"

    monkeypatch.setattr(master_fill, "launch", launch)
    runtime = _second_seat(swarm)
    swarm.put_agent(SLUG, AgentRecord("sw-master-2", "master", "master-2", seat=SECOND, state="working", started_at=1))
    if not live:
        runtime.live.discard("sw-master-2")
    actions = master_steps.respawn_seat(SLUG, swarm, runtime, "master-2", START_MS, {})
    if live:
        assert actions == [] and held == [] and "sw-master-2" in _names(swarm)
    else:
        assert actions == ["dropped the gone master sw-master-2", "spawned master sw-master-3"]
        assert held == [{"sw-slave-1", "sw-slave-2", "sw-master-1"}]


@pytest.mark.feature("killed-master-wakes-its-slave")
@pytest.mark.parametrize("pods_named", ["", "false", "true"])
@pytest.mark.parametrize("fault", ["", "never judged", "always judged", "silent hive believed", "named pods ignored"])
def test_the_registered_check_fails_once_a_killed_master_wakes_nobody(
    monkeypatch: pytest.MonkeyPatch, fault: str, pods_named: str
) -> None:
    from scripts.feature_checks import killed_master_wakes
    from scripts.hive import pod_identity
    from scripts.swarm import fresh_proof, master_start

    monkeypatch.setenv(pod_identity.SETTING, pods_named)
    if fault == "never judged":
        monkeypatch.setattr(master_start, "killed", lambda *_given: False)
    elif fault == "always judged":
        monkeypatch.setattr(master_start, "killed", lambda *_given: True)
    elif fault == "named pods ignored":
        monkeypatch.setattr(pod_identity, "enabled", lambda *_given: False)
    elif fault:
        monkeypatch.setattr(reports.Reports, "leaves_out", lambda *_given: True)
    assert fresh_proof.CHECKS["killed-master-wakes-its-slave"] is killed_master_wakes.woken
    assert fresh_proof._observe("killed-master-wakes-its-slave") is not bool(fault)


@pytest.mark.feature("slave-revives-master")
def test_the_tick_revives_the_master_two_minutes_after_the_wake_item(
    swarm: RedisStore, respawns: list[tuple[str, int]]
) -> None:
    runtime = Runtime({"sw-slave-1"})
    _pass(swarm, runtime, START_MS)
    _pass(swarm, runtime, START_MS + slave_seats.REVIVE_GRACE_MS - 1)
    assert respawns == []
    actions = _pass(swarm, runtime, START_MS + slave_seats.REVIVE_GRACE_MS)
    assert respawns == [(slave_seats.MASTER, START_MS + slave_seats.REVIVE_GRACE_MS)]
    assert f"spawned master in seat {slave_seats.MASTER}" in actions
    assert night_watch.recent_respawns(
        night_watch.read(swarm, SLUG), slave_seats.MASTER, START_MS + slave_seats.REVIVE_GRACE_MS
    ) == [START_MS + slave_seats.REVIVE_GRACE_MS]


@pytest.mark.feature("slave-revives-master")
def test_the_tick_revives_a_numbered_master_seat(swarm: RedisStore, respawns: list[tuple[str, int]]) -> None:
    masters.MasterSeats(swarm.redis).set_count(SLUG, 2)
    swarm.put_agent(SLUG, AgentRecord("sw-slave-2", SLAVE, SLAVE, seat=SLAVE_SECOND, state="working"))
    _hold_front(swarm)
    runtime = Runtime({"sw-slave-1", "sw-slave-2", "sw-master-1"})
    _pass(swarm, runtime, START_MS)
    assert set(slave_seats.down_records(swarm, SLUG)) == {SECOND}
    _pass(swarm, runtime, START_MS + slave_seats.REVIVE_GRACE_MS)
    assert respawns == [("master-2", START_MS + slave_seats.REVIVE_GRACE_MS)]
    assert "sw-slave-2" in _names(swarm)


def _second_seat(swarm: RedisStore) -> Runtime:
    """A swarm of two master seats, both held by live masters with their slaves beside them."""
    masters.MasterSeats(swarm.redis).set_count(SLUG, 2)
    _hold_front(swarm)
    swarm.put_agent(SLUG, AgentRecord("sw-slave-2", SLAVE, SLAVE, seat=SLAVE_SECOND, state="working"))
    swarm.put_agent(SLUG, AgentRecord("sw-master-2", "master", "master-2", seat=SECOND, state="working"))
    swarm.seats.occupy(SECOND, "sw-master-2", at=1)
    return Runtime({"sw-slave-1", "sw-slave-2", "sw-master-1", "sw-master-2"})


def _ask_to_retire(swarm: RedisStore, asks: dict[str, list[Any]]) -> None:
    client: Any = swarm.redis
    client.hset(masters.MasterSeats(client).key(SLUG), master_scale.RETIRING, json.dumps(asks))


def _second_master_leaves(swarm: RedisStore, runtime: Runtime) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-2", "master", "master-2", seat=SECOND, state="finished"))
    runtime.live.discard("sw-master-2")


@pytest.mark.feature("retiring-master-seat-not-down")
@pytest.mark.parametrize("spent", [[], [START_MS, START_MS + 1, START_MS + 2]])
def test_a_retiring_seat_whose_master_left_gives_no_wake_no_revive_and_no_alert(
    swarm: RedisStore, respawns: list[tuple[str, int]], spent: list[int]
) -> None:
    runtime, ledger = _second_seat(swarm), Ledger()
    _spend(swarm, "master-2", spent)
    _ask_to_retire(swarm, {SECOND: [START_MS, "ask"]})
    _second_master_leaves(swarm, runtime)
    actions = _pass(swarm, runtime, START_MS, ledger)
    actions += _pass(swarm, runtime, START_MS + slave_seats.REVIVE_GRACE_MS, ledger)
    assert slave_seats.WOKEN.format(master=SECOND, slave=SLAVE_SECOND) not in actions
    assert slave_seats.down_records(swarm, SLUG) == {}
    assert InboxStore(swarm.redis).inbox(SLAVE_SECOND) == []
    assert respawns == [] and ledger.raised == []


@pytest.mark.feature("retiring-master-seat-not-down")
@pytest.mark.parametrize("asked", [True, False])
def test_a_master_that_dies_with_no_open_retire_ask_is_woken_for_and_revived(
    swarm: RedisStore, respawns: list[tuple[str, int]], asked: bool
) -> None:
    runtime = _second_seat(swarm)
    if asked:
        _ask_to_retire(swarm, {SECOND: [START_MS, "ask"]})
        _pass(swarm, runtime, START_MS)
        _ask_to_retire(swarm, {})
    _second_master_leaves(swarm, runtime)
    died = START_MS + MINUTE_MS
    assert slave_seats.WOKEN.format(master=SECOND, slave=SLAVE_SECOND) in _pass(swarm, runtime, died)
    _pass(swarm, runtime, died + slave_seats.REVIVE_GRACE_MS)
    assert respawns == [("master-2", died + slave_seats.REVIVE_GRACE_MS)]


@pytest.mark.feature("retiring-master-seat-not-down")
def test_a_revive_asked_for_a_retiring_seat_answers_so_and_spends_no_respawn(swarm: RedisStore) -> None:
    _second_seat(swarm)
    _ask_to_retire(swarm, {SECOND: [START_MS, "ask"]})
    answer = slave_seats.revive(swarm, SLUG, "master-2", START_MS, lambda: ["respawned"])
    assert answer == [f"master seat {SECOND} is retiring as the swarm shrinks, so it is not revived"]
    assert night_watch.read(swarm, SLUG) == {}


@pytest.mark.feature("slave-revives-master")
def test_a_spent_budget_raises_one_alert_and_mail_and_holding_the_master_closes_it(
    swarm: RedisStore, respawns: list[tuple[str, int]], mail: list[tuple[str, str]]
) -> None:
    _spend(swarm, slave_seats.MASTER, [START_MS, START_MS + 1, START_MS + 2])
    runtime, ledger = Runtime({"sw-slave-1"}), Ledger()
    _pass(swarm, runtime, START_MS, ledger)
    assert ledger.raised == []
    actions = _pass(swarm, runtime, START_MS + slave_seats.REVIVE_GRACE_MS, ledger)
    [(slug, source, text, item)] = ledger.raised
    assert (slug, source, item) == (SLUG, slave_seats.REVIVE_SOURCE, FRONT)
    assert FRONT in text and "3" in text
    assert slave_seats.MASTER_LOST_RAISED.format(master=FRONT) in actions
    assert len(mail) == 1 and FRONT in mail[0][1]
    _pass(swarm, runtime, START_MS + 3 * MINUTE_MS, ledger)
    assert len(ledger.raised) == 1 and len(mail) == 1
    _hold_front(swarm)
    runtime.live.add("sw-master-1")
    _pass(swarm, runtime, START_MS + 4 * MINUTE_MS, ledger)
    assert ledger.closed == [(SLUG, FRONT, slave_seats.MASTER_HELD)]


@pytest.mark.feature("slave-revives-master")
def test_a_spent_numbered_seat_budget_raises_its_alert_with_no_mail(
    swarm: RedisStore, respawns: list[tuple[str, int]], mail: list[tuple[str, str]]
) -> None:
    masters.MasterSeats(swarm.redis).set_count(SLUG, 2)
    swarm.put_agent(SLUG, AgentRecord("sw-slave-2", SLAVE, SLAVE, seat=SLAVE_SECOND, state="working"))
    _hold_front(swarm)
    _spend(swarm, "master-2", [START_MS, START_MS + 1, START_MS + 2])
    runtime, ledger = Runtime({"sw-slave-1", "sw-slave-2", "sw-master-1"}), Ledger()
    _pass(swarm, runtime, START_MS, ledger)
    _pass(swarm, runtime, START_MS + slave_seats.REVIVE_GRACE_MS, ledger)
    assert [raised[3] for raised in ledger.raised] == [SECOND]
    assert mail == []


class FlakyLedger(Ledger):
    """A ledger that refuses its first raise and its first close, then takes them."""

    def __init__(self) -> None:
        super().__init__()
        self.refusals = {"raise", "close"}

    def raise_alert(self, slug: str, source: str, text: str, item: str | None = None) -> None:
        if "raise" in self.refusals:
            self.refusals.discard("raise")
            raise OSError("ledger offline")
        super().raise_alert(slug, source, text, item)

    def close_item_alerts(self, slug: str, item: str, outcome: str) -> None:
        if "close" in self.refusals:
            self.refusals.discard("close")
            raise OSError("ledger offline")
        super().close_item_alerts(slug, item, outcome)


@pytest.mark.feature("slave-revives-master")
def test_a_refused_alert_is_raised_on_the_next_pass_and_a_refused_close_is_retried(
    swarm: RedisStore, respawns: list[tuple[str, int]], mail: list[tuple[str, str]]
) -> None:
    _spend(swarm, slave_seats.MASTER, [START_MS, START_MS + 1, START_MS + 2])
    runtime, ledger = Runtime({"sw-slave-1"}), FlakyLedger()
    _pass(swarm, runtime, START_MS, ledger)
    actions = _pass(swarm, runtime, START_MS + slave_seats.REVIVE_GRACE_MS, ledger)
    assert any("ledger offline" in line for line in actions) and ledger.raised == [] and mail == []
    _pass(swarm, runtime, START_MS + 3 * MINUTE_MS, ledger)
    assert [raised[3] for raised in ledger.raised] == [FRONT] and len(mail) == 1
    _hold_front(swarm)
    runtime.live.add("sw-master-1")
    _pass(swarm, runtime, START_MS + 4 * MINUTE_MS, ledger)
    assert ledger.closed == [] and FRONT in slave_seats.down_records(swarm, SLUG)
    _pass(swarm, runtime, START_MS + 5 * MINUTE_MS, ledger)
    assert ledger.closed == [(SLUG, FRONT, slave_seats.MASTER_HELD)]
    assert slave_seats.down_records(swarm, SLUG) == {}


@pytest.mark.feature("slave-revives-master")
def test_a_pass_with_no_ledger_client_keeps_the_raise_and_the_close_pending(
    swarm: RedisStore, respawns: list[tuple[str, int]], mail: list[tuple[str, str]]
) -> None:
    def bare(now_ms: int) -> list[str]:
        return slave_seats.run(SLUG, swarm.config(SLUG), swarm, runtime, {}, now_ms, None)

    _spend(swarm, slave_seats.MASTER, [START_MS, START_MS + 1, START_MS + 2])
    runtime, ledger = Runtime({"sw-slave-1"}), Ledger()
    bare(START_MS)
    actions = bare(START_MS + slave_seats.REVIVE_GRACE_MS)
    assert slave_seats.MASTER_LOST_RAISED.format(master=FRONT) not in actions and mail == []
    assert not slave_seats.down_records(swarm, SLUG)[FRONT]["alerted"]
    _pass(swarm, runtime, START_MS + 3 * MINUTE_MS, ledger)
    assert [raised[3] for raised in ledger.raised] == [FRONT] and len(mail) == 1
    _hold_front(swarm)
    runtime.live.add("sw-master-1")
    bare(START_MS + 4 * MINUTE_MS)
    assert ledger.closed == [] and FRONT in slave_seats.down_records(swarm, SLUG)
    _pass(swarm, runtime, START_MS + 5 * MINUTE_MS, ledger)
    assert ledger.closed == [(SLUG, FRONT, slave_seats.MASTER_HELD)]
    assert slave_seats.down_records(swarm, SLUG) == {}


@pytest.mark.feature("master-revive-shared-budget")
def test_a_revive_inside_five_minutes_of_the_last_respawn_names_the_next_allowed_time(swarm: RedisStore) -> None:
    calls: list[int] = []

    def respawn() -> list[str]:
        calls.append(1)
        return ["spawned master"]

    assert slave_seats.revive(swarm, SLUG, slave_seats.MASTER, START_MS, respawn) == ["spawned master"]
    later = START_MS + night_watch.REVIVE_GAP_MS - 1
    assert slave_seats.revive(swarm, SLUG, slave_seats.MASTER, later, respawn) == [
        slave_seats.REVIVE_WAITS.format(master=FRONT, at=slave_seats.clock(START_MS + night_watch.REVIVE_GAP_MS))
    ]
    assert calls == [1]
    assert slave_seats.revive(swarm, SLUG, slave_seats.MASTER, later + 1, respawn) == ["spawned master"]


@pytest.mark.feature("master-revive-shared-budget")
def test_the_night_watch_respawns_count_against_the_slave_revive(swarm: RedisStore) -> None:
    _spend(swarm, slave_seats.MASTER, [START_MS - 20 * MINUTE_MS, START_MS - 10 * MINUTE_MS])
    assert night_watch.take_respawn(swarm, SLUG, slave_seats.MASTER, START_MS) == 0
    state = night_watch.read(swarm, SLUG)
    assert state["respawns"] == [START_MS - 20 * MINUTE_MS, START_MS - 10 * MINUTE_MS, START_MS]
    assert len(night_watch.recent_respawns(state, slave_seats.MASTER, START_MS)) == 3
    assert night_watch.take_respawn(swarm, SLUG, slave_seats.MASTER, START_MS + 6 * MINUTE_MS) == (
        START_MS - 20 * MINUTE_MS + night_watch.RESPAWN_WINDOW_MS
    )


@pytest.mark.feature("master-revive-shared-budget")
def test_a_numbered_seat_keeps_its_own_budget_list(swarm: RedisStore) -> None:
    _spend(swarm, slave_seats.MASTER, [START_MS, START_MS + 1, START_MS + 2])
    assert night_watch.respawn_key(slave_seats.MASTER) == "respawns"
    assert night_watch.respawn_key("master-2") == "respawns master-2"
    assert night_watch.take_respawn(swarm, SLUG, "master-2", START_MS + 3) == 0
    assert night_watch.read(swarm, SLUG)["respawns master-2"] == [START_MS + 3]


@pytest.mark.feature("master-revive-shared-budget")
def test_the_take_bumps_the_night_watch_generation_and_drops_respawns_older_than_an_hour(swarm: RedisStore) -> None:
    swarm.redis.set(
        swarm.key(SLUG, night_watch.KEY), json.dumps({"generation": 4, "respawns": [START_MS - 61 * MINUTE_MS]})
    )
    assert night_watch.take_respawn(swarm, SLUG, slave_seats.MASTER, START_MS) == 0
    assert night_watch.read(swarm, SLUG) == {"generation": 5, "respawns": [START_MS]}


@pytest.mark.feature("master-revive-shared-budget")
def test_a_take_that_loses_its_compare_and_set_reads_the_budget_again(swarm: RedisStore) -> None:
    lost = [1]

    def racing(name: str, *_: Any) -> None:
        if name == "EVAL" and lost:
            lost.pop()
            swarm.redis.set(swarm.key(SLUG, night_watch.KEY), json.dumps({"generation": 7, "respawns": []}))

    swarm.redis.server.on_command = racing
    assert night_watch.take_respawn(swarm, SLUG, slave_seats.MASTER, START_MS) == 0
    assert night_watch.read(swarm, SLUG) == {"generation": 8, "respawns": [START_MS]}


@pytest.mark.feature("master-revive-shared-budget")
def test_a_take_that_keeps_losing_waits_one_revive_gap(swarm: RedisStore) -> None:
    calls: list[int] = []

    def losing(name: str, *_: Any) -> None:
        if name == "EVAL":
            calls.append(1)
            raced = {"generation": 7 + len(calls), "respawns": []}
            swarm.redis.set(swarm.key(SLUG, night_watch.KEY), json.dumps(raced))

    swarm.redis.server.on_command = losing
    assert night_watch.take_respawn(swarm, SLUG, slave_seats.MASTER, START_MS) == START_MS + night_watch.REVIVE_GAP_MS
    assert len(calls) == night_watch.TAKE_ATTEMPTS


@pytest.mark.feature("master-revive-shared-budget")
def test_next_respawn_time_follows_three_an_hour_five_minutes_apart() -> None:
    assert night_watch.next_respawn_ms([], START_MS) == 0
    assert night_watch.next_respawn_ms([START_MS - night_watch.REVIVE_GAP_MS], START_MS) == 0
    assert night_watch.next_respawn_ms([START_MS - MINUTE_MS], START_MS) == START_MS + 4 * MINUTE_MS
    assert night_watch.next_respawn_ms([START_MS - 30 * MINUTE_MS, START_MS - 20 * MINUTE_MS], START_MS) == 0
    three = [START_MS - 40 * MINUTE_MS, START_MS - 30 * MINUTE_MS, START_MS - 20 * MINUTE_MS]
    assert night_watch.next_respawn_ms(three, START_MS) == START_MS + 20 * MINUTE_MS


@pytest.mark.feature("slave-revives-master")
def test_the_revive_target_is_the_callers_paired_master_or_any_seat_for_the_operator(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-2", SLAVE, SLAVE, seat=SLAVE_SECOND, state="working"))
    assert slave_seats.revive_target(swarm, SLUG, "sw-slave-1", None) == "master"
    assert slave_seats.revive_target(swarm, SLUG, "sw-slave-2", "master-2") == "master-2"
    assert slave_seats.revive_target(swarm, SLUG, "operator", None) == "master"
    assert slave_seats.revive_target(swarm, SLUG, "operator", "master-2") == "master-2"
    with pytest.raises(SwarmError, match=slave_seats.REVIVE_REFUSED):
        slave_seats.revive_target(swarm, SLUG, "sw-slave-2", "master")


@pytest.mark.feature("slave-revives-master")
def test_the_revive_command_refuses_a_caller_that_is_not_a_slave_or_the_operator(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import cli

    swarm.put_agent(SLUG, AgentRecord("sw-eng-1", "eng", "t1", state="working"))
    monkeypatch.setattr(master_steps, "revive_master", lambda *args: pytest.fail("revived"))
    args = argparse.Namespace(slug=SLUG, action="revive", seat=None, name="sw-eng-1")
    with pytest.raises(SwarmError, match=slave_seats.REVIVE_REFUSED):
        cli.cmd_master(swarm, args)


@pytest.mark.feature("slave-revives-master")
def test_the_revive_command_revives_the_paired_master_and_prints_the_actions(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import cli

    calls: list[tuple[str, Any, str]] = []

    def revive_master(slug: str, store: Any, runtime: Any, now_ms: int, seat: str) -> list[str]:
        calls.append((slug, runtime, seat))
        return ["spawned master sw-master-2"]

    monkeypatch.setattr(master_steps, "revive_master", revive_master)
    monkeypatch.setattr(cli, "routed", lambda herdr: "routed runtime")
    monkeypatch.setattr(cli, "HerdrRuntime", lambda: "herdr")
    cli.cmd_master(swarm, argparse.Namespace(slug=SLUG, action="revive", seat=None, name="sw-slave-1"))
    assert calls == [(SLUG, "routed runtime", "master")]
    assert json.loads(capsys.readouterr().out) == ["spawned master sw-master-2"]


@pytest.mark.feature("slave-revives-master")
def test_the_revive_command_names_the_next_pass_when_the_tick_lock_is_held(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from scripts.swarm import tick
    from scripts.swarm_v2 import revive_requests

    monkeypatch.setattr(tick, "_under_tick_lock", lambda *args: [])
    monkeypatch.setattr(master_steps, "_master_tools", lambda *args: SimpleNamespace(coordination=None))
    [answer] = slave_seats.revive_command(swarm, SLUG, "sw-slave-1", None, START_MS, Runtime(set()))
    assert FRONT in answer and "next pass" in answer
    assert list(revive_requests.waiting(swarm, SLUG, START_MS)) == [FRONT]


@pytest.mark.feature("slave-revives-master")
def test_revive_master_takes_the_budget_and_respawns_the_seat_under_the_tick_lock(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, respawns: list[tuple[str, int]]
) -> None:
    from types import SimpleNamespace

    from scripts.swarm import tick

    locks: list[str] = []

    def under_tick_lock(slug: str, store: Any, act: Any, caller: str, coordination: Any) -> list[str]:
        locks.append(caller)
        return act(store.config(slug), "held")

    fenced = SimpleNamespace(fence=lambda held, deployment, deadline: "fenced runtime")
    monkeypatch.setattr(tick, "_under_tick_lock", under_tick_lock)
    monkeypatch.setattr(master_steps, "_master_tools", lambda *args: SimpleNamespace(runtime=fenced, coordination=None))
    assert master_steps.revive_master(SLUG, swarm, Runtime(set()), START_MS, "master-2") == [
        "spawned master in seat master-2"
    ]
    assert locks == ["revive master"] and respawns == [("master-2", START_MS)]
    assert night_watch.read(swarm, SLUG)["respawns master-2"] == [START_MS]


@pytest.mark.feature("slave-revives-master")
def test_respawn_seat_fills_an_empty_numbered_seat_and_leaves_a_taken_one(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm_v2 import master_fill

    placed: list[str] = []
    monkeypatch.setattr(
        master_fill,
        "launch",
        lambda slug, config, store, runtime, seat, payload, now: placed.append(seat) or f"spawned in {seat}",
    )
    assert master_steps.respawn_seat(SLUG, swarm, Runtime(set()), "master-2", START_MS, {}) == ["spawned in master-2"]
    swarm.put_agent(SLUG, AgentRecord("sw-master-2", "master", "master-2", seat=SECOND, state="working"))
    assert master_steps.respawn_seat(SLUG, swarm, Runtime(set()), "master-2", START_MS, {}) == []
    assert placed == ["master-2"]


@pytest.mark.feature("slave-revives-master")
def test_a_revive_outside_the_tick_pass_keeps_every_saved_phase_owner(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from scripts.swarm import tick

    seats = masters.MasterSeats(swarm.redis)
    seats.set_count(SLUG, 2)
    ledger = {"phases": [{"id": "p1"}, {"id": "p2"}, {"id": "p3"}]}
    saved = seats.owners(SLUG, ledger)
    docs: list[dict[str, Any]] = []

    def respawn_seat(*args: Any) -> list[str]:
        docs.append(args[5])
        return ["spawned master in seat master-2"]

    fenced = SimpleNamespace(fence=lambda held, deployment, deadline: "fenced runtime")
    monkeypatch.setattr(tick, "_under_tick_lock", lambda slug, store, act, caller, coordination: act(None, "held"))
    monkeypatch.setattr(master_steps, "_master_tools", lambda *args: SimpleNamespace(runtime=fenced, coordination=None))
    monkeypatch.setattr(master_steps, "respawn_seat", respawn_seat)
    master_steps.revive_master(SLUG, swarm, Runtime(set()), START_MS, "master-2")
    [doc] = docs
    assert sorted(phase["id"] for phase in doc["phases"]) == ["p1", "p2", "p3"]
    assert seats.owners(SLUG, doc) == saved and set(saved.values()) == {FRONT, SECOND}


@pytest.mark.feature("slave-revives-master")
def test_respawn_seat_drops_the_gone_front_door_master_and_forces_its_launch(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import tick

    forced: list[bool] = []
    monkeypatch.setattr(tick, "_recover_master", lambda *args: [])
    monkeypatch.setattr(tick, "_master", lambda *args, forced=False: forced_calls(forced))

    def forced_calls(value: bool) -> list[str]:
        forced.append(value)
        return ["spawned master sw-master-3"]

    _hold_front(swarm)
    dropped: list[str] = []
    actions = master_steps.respawn_seat(SLUG, swarm, Runtime(set()), "master", START_MS, {}, dropped.append)
    assert dropped == ["sw-master-1"] and forced == [True]
    assert actions == [
        "dropped the gone master sw-master-1 rule=respawn_front beat_age_ms=never",
        "spawned master sw-master-3",
    ]


@pytest.mark.feature("slave-revives-master")
def test_the_slave_prompt_puts_the_revive_command_first_when_its_master_is_down() -> None:
    task = {"id": "slave-2", "title": "slave of master sw-master-2", "master": "sw-master-2"}
    text = prompt.build_slave(SLUG, "/repo", "sw-slave-2", task)
    assert slave_seats.REVIVE_RULE.format(slug=SLUG) in text
    assert f"agentihooks swarm {SLUG} master revive" in text
