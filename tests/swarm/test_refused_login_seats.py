from pathlib import Path

import pytest

from scripts.feature_checks import refused_login_seats
from scripts.handoff import transfers
from scripts.swarm import idle, operator_grace, revoked_seats
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore
from scripts.tick.steps.agents import _reap
from tests.swarm.test_master_stall import START, SlugLedger, master
from tests.swarm.test_tick import FakeRuntime
from tests.swarm.test_tick import store as store

NOW = START + 60_000


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "ah")


def _refuse(store: RedisStore, name: str, *words: str, silent: bool = True, at: int = NOW) -> None:
    found = idle.RefusedLogin(slot=3, silent=silent, words=list(words), at=at)
    idle.refuse_login(store.redis, "sw", name, found)


def _slave(store: RedisStore, runtime: FakeRuntime) -> AgentRecord:
    agent = AgentRecord("slave@sw-1", SLAVE, SLAVE, pane_id="w1:s1", started_at=START, seat="slave@sw", state="working")
    store.put_agent("sw", agent)
    store.seats.occupy(agent.seat, agent.name, START)
    runtime.live.add(agent.name)
    return agent


def _pass(store: RedisStore, runtime: FakeRuntime, now_ms: int = NOW) -> list[str]:
    return _reap("sw", store, SlugLedger([]), runtime, {}, now_ms)


@pytest.mark.feature("master-login-refused-seats-restart")
def test_master_and_slave_of_a_refused_slot_run_on_the_other_login_with_the_waiting_words_in_the_handoff() -> None:
    assert refused_login_seats.main([]) == 0


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_master_the_operator_waits_for_is_recycled_at_once_when_it_can_no_longer_answer(store: RedisStore) -> None:
    agent, runtime = master(store)
    idle.prompted(store.redis, "sw", agent.name, NOW - 5000)
    assert operator_grace.held(store.redis, "sw", agent.name, NOW)
    _refuse(store, agent.name, "do this\n## now")
    assert not operator_grace.held(store.redis, "sw", agent.name, NOW)
    said = f"recycled master {agent.name} in its seat: master login slot 3 was refused"
    assert _pass(store, runtime) == [said]
    [row] = transfers.list_transfers(store, "sw")
    assert (row["reason"], row["predecessor"], row["seat"]) == (revoked_seats.REFUSED, agent.name, agent.seat)
    assert row["next"] == "Answer the operator's words quoted under Stopped at before anything else."
    assert f"the service refused the login of master login slot 3, which {agent.name} ran on" in row["handoff"]
    assert "> do this\n> ## now" in row["handoff"] and row["handoff"].endswith("<!-- handoff complete -->\n")
    assert store.handoff("sw", MASTER) == row["handoff"]


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_master_that_still_answers_him_stays_with_its_slave_while_he_talks_to_it(store: RedisStore) -> None:
    agent, runtime = master(store)
    idle.prompted(store.redis, "sw", agent.name, NOW - 5000)
    _refuse(store, agent.name, silent=False)
    slave = _slave(store, runtime)
    _refuse(store, slave.name)
    stays = f"{agent.name} stays: {operator_grace.TALKING}"
    assert sorted(_pass(store, runtime)) == [
        f"holding {agent.name} in its seat, {stays}",
        f"holding {slave.name} in its seat, {stays}",
    ]
    assert runtime.killed == []
    later = NOW + operator_grace.GRACE_MS
    for name in (agent.name, slave.name):
        _refuse(store, name, silent=False, at=later)
    assert sorted(_pass(store, runtime, later)) == [
        f"recycled master {agent.name} in its seat: master login slot 3 was refused",
        f"retired {slave.name}: master login slot 3 was refused",
    ]


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_reading_that_is_no_longer_fresh_ends_nobody(store: RedisStore) -> None:
    agent, runtime = master(store)
    _refuse(store, agent.name, at=NOW - idle.REFUSED_FRESH_MS)
    assert not any("refused" in action for action in _pass(store, runtime))
    assert [a.state for a in store.agents("sw")] != ["finished"]


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_slave_is_retired_with_its_own_handoff_and_kept_while_it_will_not_end(store: RedisStore) -> None:
    runtime = FakeRuntime()
    agent = _slave(store, runtime)
    _refuse(store, agent.name)
    runtime.stuck.add(agent.name)
    waits = f"could not retire {agent.name}, master login slot 3 was refused, retrying next tick"
    assert _pass(store, runtime) == [waits]
    assert transfers.list_transfers(store, "sw") == []
    runtime.stuck.clear()
    assert _pass(store, runtime) == [f"retired {agent.name}: master login slot 3 was refused"]
    assert runtime.killed == [agent.name] and store.agents("sw") == []
    [row] = transfers.list_transfers(store, "sw")
    assert (row["task"], row["seat"]) == (SLAVE, "slave@sw")
    assert row["next"] == "Re-read the ledger and the slave inbox, then continue as slave."
    assert "inbox:slave" in row["handoff"] and "no answer seen" not in row["handoff"]


@pytest.mark.feature("master-login-refused-seats-restart")
def test_the_handoff_of_a_numbered_master_leaves_the_one_of_the_front_door_alone(store: RedisStore) -> None:
    runtime = FakeRuntime()
    agent = AgentRecord("master@sw-7", MASTER, "master-2", pane_id="w1:p2", started_at=START, seat="master-2@sw")
    store.put_agent("sw", agent)
    store.seats.occupy(agent.seat, agent.name, START)
    runtime.live.add(agent.name)
    _refuse(store, agent.name)
    assert _pass(store, runtime) == [f"recycled master {agent.name} in its seat: master login slot 3 was refused"]
    assert store.handoff("sw", MASTER) == ""
    assert agent.name in store.handoff("sw", "master-2") and store.handoff_seat("sw", "master-2") == agent.seat


@pytest.mark.feature("master-login-refused-seats-restart")
def test_an_agent_of_another_lane_has_no_refused_master_login(store: RedisStore) -> None:
    worker = AgentRecord("engineer@sw-1", "eng", "t1")
    _refuse(store, worker.name)
    assert revoked_seats.refused_login(store, "sw", worker, NOW) is None
