import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import master_claude_login as login
from scripts.hive import login_screens
from scripts.inbox.store import InboxStore
from scripts.swarm import idle, launch_check, live_binding, master_retire, operator_grace
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import tick
from scripts.tick.steps import observe
from tests.swarm.test_tick import FakeLedger, FakeRuntime

FORMER, STORED = "team", "homeatexample_com"
Swarm = tuple[RedisStore, FakeRuntime, FakeLedger, AgentRecord]


@pytest.fixture
def swarm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Swarm:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=0, max_ci=0))
    runtime, ledger = FakeRuntime(), FakeLedger([])
    tick("sw", store, ledger, runtime, 100)
    master = next(a for a in store.agents("sw") if a.lane == MASTER)
    master = replace(master, profile="master", model="opus", effort="high", account=FORMER)
    store.put_agent("sw", master)
    launch_check.forget(store, "sw", master.name)
    monkeypatch.setattr(
        runtime,
        "bindings",
        lambda agents: {
            a.name: {
                **live_binding.assignment(a),
                "hooks": True,
                **({"account": FORMER} if a.account == STORED else {}),
            }
            for a in agents
            if a.name in runtime.live
        },
    )
    return store, runtime, ledger, master


def move(store: RedisStore, *names: str) -> None:
    folder = login.home(1)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "home@example.com"}}))
    (login.root(1) / login.OWNER).write_text(json.dumps({"epoch": 1, "holders": dict.fromkeys(names, os.getpid())}))
    (login.root(1) / login.MOVED).write_text(json.dumps({"sessions": list(names)}))
    hosted = [("sw", agent) for agent in store.agents("sw") if agent.name in names]
    login_screens.moves(hosted, store.put_agent, lambda slug, name, number, account, text: True)


def account(store: RedisStore, name: str) -> str:
    return next(a.account for a in store.agents("sw") if a.name == name)


def asks(store: RedisStore, name: str) -> list[str]:
    seat = store.seats.seat_of(name) or name
    return [i.ref for i in InboxStore(store.redis).inbox(seat) if i.ref.startswith(f"{master_retire.REF}:")]


@pytest.mark.feature("master-login-dead-sessions-move")
def test_a_master_whose_record_the_hive_moved_to_the_account_of_its_slot_is_asked_for_its_handoff(
    swarm: Swarm,
) -> None:
    store, runtime, ledger, master = swarm
    assert not any("mismatched" in action for action in tick("sw", store, ledger, runtime, 200))
    move(store, master.name)
    assert account(store, master.name) == STORED
    actions = tick("sw", store, ledger, runtime, 300)
    assert f"asked {master.name} for a handoff before retiring it: mismatched account" in actions
    assert runtime.killed == [] and len(asks(store, master.name)) == 1


@pytest.mark.feature("master-login-dead-sessions-move")
def test_a_moved_master_the_operator_talks_to_keeps_its_seat_and_is_asked_for_nothing(swarm: Swarm) -> None:
    store, runtime, ledger, master = swarm
    move(store, master.name)
    idle.prompted(store.redis, "sw", master.name, 200)
    actions = tick("sw", store, ledger, runtime, 300)
    assert f"holding {master.name} in its seat: {operator_grace.TALKING}" in actions
    assert master.name not in runtime.killed and asks(store, master.name) == []
    assert account(store, master.name) == STORED


@pytest.mark.feature("master-login-dead-sessions-move")
def test_a_slave_whose_record_the_hive_moved_to_the_account_of_its_slot_is_retired(swarm: Swarm) -> None:
    store, runtime, ledger, master = swarm
    slave = AgentRecord(
        "slave@sw-1", SLAVE, "", pane_id="w1:s1", harness="claude", profile="slave", model="opus", effort="high"
    )
    store.put_agent("sw", replace(slave, account=FORMER))
    runtime.live.add(slave.name)
    assert observe._verify("sw", store, ledger, runtime, {}, 200) == []
    move(store, slave.name)
    assert account(store, slave.name) == STORED
    actions = observe._verify("sw", store, ledger, runtime, {}, 300)
    assert actions == [f"retired {slave.name} after mismatched account"]
    assert runtime.killed == [slave.name]
    assert [a.name for a in store.agents("sw")] == [master.name]
