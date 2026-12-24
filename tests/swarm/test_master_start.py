import json
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm.store import MASTER, RedisStore, SwarmError
from scripts.swarm.tick import tick
from tests.swarm.test_tick import FakeRuntime, masters, store, tasks  # noqa: F401

pytestmark = pytest.mark.unit
DEADLINE = 120_000


@pytest.fixture(autouse=True)
def startup_inside_the_down_window(monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_MASTER_DOWN_MINUTES", "60")


class StartupRuntime(FakeRuntime):
    def __init__(self):
        super().__init__()
        self.registered = set()

    def reported(self, agent):
        return agent.name in self.registered


def test_unreported_master_retries_original_handoff_then_alerts_once(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    store.put_handoff("sw", MASTER, "Original complete handoff")
    tick("sw", store, ledger, runtime, 1)
    first, original = runtime.masters[0]
    tick("sw", store, ledger, runtime, DEADLINE)
    assert len(runtime.masters) == 1
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert len(runtime.masters) == 2
    assert first in runtime.killed
    assert runtime.masters[1][1] == original
    actions = tick("sw", store, ledger, runtime, 2 * DEADLINE + 1)
    assert "master startup failed twice, raised to the operator" in actions
    alerts = [text for text in ledger.notes if "hook" in text]
    assert len(alerts) == 1
    assert alerts == [
        "The master reported no hook within two minutes on either launch. The operator has been alerted; automatic retries continue every five minutes. The original handoff is retained."
    ]
    tick("sw", store, ledger, runtime, 10 * DEADLINE)
    assert len(runtime.masters) == 3
    assert [text for text in ledger.notes if "hook" in text] == alerts
    assert store.handoff("sw", MASTER) == "Original complete handoff"


class DeferredRuntime(StartupRuntime):
    def spawn(self, config, lane, name, task):
        placed = super().spawn(config, lane, name, task)
        budget = {"state": "pending", "report": "/r.json", "deadline_ms": 660_000}
        return replace(placed, profile_decision={"validation": budget}) if lane == MASTER else placed


def test_a_deferred_master_launch_has_its_launch_budget_to_report_a_hook(store):  # noqa: F811
    runtime, ledger = DeferredRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    first = runtime.masters[0][0]
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    tick("sw", store, ledger, runtime, 660_000)
    assert len(runtime.masters) == 1
    assert first not in runtime.killed
    tick("sw", store, ledger, runtime, 660_001)
    assert len(runtime.masters) == 2
    assert first in runtime.killed


def test_the_hook_deadline_is_never_shorter_than_two_minutes():
    from scripts.swarm import master_start
    from scripts.swarm.store import AgentRecord

    agent = AgentRecord("master@a1b2c3-0001", MASTER, MASTER)
    assert master_start.deadline_ms(agent) == DEADLINE
    short = replace(agent, profile_decision={"validation": {"deadline_ms": 1_000}})
    assert master_start.deadline_ms(short) == DEADLINE
    long = replace(agent, profile_decision={"validation": {"deadline_ms": 660_000}})
    assert master_start.deadline_ms(long) == 660_000


def test_first_hook_confirms_startup_and_prevents_retry(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    store.put_handoff("sw", MASTER, "Original handoff")
    tick("sw", store, ledger, runtime, 1)
    master = masters(store)[0]
    assert master.state == "starting"
    runtime.registered.add(master.name)
    tick("sw", store, ledger, runtime, 2)
    assert masters(store)[0].state == "working"
    assert store.handoff("sw", MASTER) == ""
    assert store.redis.get(store.key("sw", "master-start")) is None
    tick("sw", store, ledger, runtime, 3 * DEADLINE)
    assert len(runtime.masters) == 1


@pytest.mark.feature("starting-master-hooks-beat-kept")
def test_a_master_whose_hooks_beat_is_kept_when_no_runtime_report_reaches(store):  # noqa: F811
    from scripts.swarm import idle

    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    master = masters(store)[0]
    idle.beat(store.redis, "sw", master.name, "working", master.launched_at or master.started_at)
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert masters(store)[0].state == "working"
    assert master.name not in runtime.killed
    assert store.redis.get(store.key("sw", "master-start")) is None
    tick("sw", store, ledger, runtime, 3 * DEADLINE)
    assert len(runtime.masters) == 1


@pytest.mark.feature("starting-master-hooks-beat-kept")
def test_a_hook_beat_from_before_the_launch_does_not_keep_the_master(store):  # noqa: F811
    from scripts.swarm import idle

    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    master = masters(store)[0]
    idle.beat(store.redis, "sw", master.name, "working", (master.launched_at or master.started_at) - 1)
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert master.name in runtime.killed


@pytest.mark.feature("starting-master-hooks-beat-kept")
def test_a_master_with_no_launch_time_counts_its_beat_from_its_start(store):  # noqa: F811
    from scripts.swarm import idle, master_start
    from scripts.swarm.store import AgentRecord

    agent = AgentRecord("master@sw-1", MASTER, MASTER, started_at=1000, launched_at=0)
    idle.beat(store.redis, "sw", agent.name, "working", 999)
    assert master_start.hooked(store, "sw", agent) is False
    idle.beat(store.redis, "sw", agent.name, "working", 1000)
    assert master_start.hooked(store, "sw", agent) is True


def test_dead_launch_retries_without_waiting_for_worker_grace(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    store.put_handoff("sw", MASTER, "Retain this handoff")
    tick("sw", store, ledger, runtime, 1)
    runtime.live.clear()
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert len(runtime.masters) == 2
    assert runtime.masters[-1][1]["handoff"] == "Retain this handoff"


def test_an_unreported_launch_is_retired_with_the_master_scratch_homes(store, scratch):  # noqa: F811
    homes, runtime, ledger = scratch(MASTER), StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    old = masters(store)[0]
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert runtime.homes[old.name] == homes


def test_stuck_launch_alerts_and_keeps_original_until_retirement_succeeds(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    old = masters(store)[0]
    runtime.stuck.add(old.name)
    actions = tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert len(runtime.masters) == 1
    assert actions == [f"could not retire unreported master {old.name}, retrying next tick"]
    alert = "The master reported no hook and its launch could not be retired. Operator action is required."
    assert ledger.notes.count(alert) == 1
    tick("sw", store, ledger, runtime, DEADLINE + 2)
    assert ledger.notes.count(alert) == 1
    assert len([text for text in ledger.notes if "hook" in text]) == 1
    runtime.stuck.clear()
    tick("sw", store, ledger, runtime, DEADLINE + 2)
    assert len(runtime.masters) == 2


def test_stopping_cancels_startup_without_relaunch(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    store.update("sw", state="stopping")
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert len(runtime.masters) == 1
    assert store.redis.get(store.key("sw", "master-start")) is None


def test_startup_spawn_exceptions_are_bounded(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    runtime.crash = RuntimeError("launch refused")
    with patch.object(runtime, "spawn", wraps=runtime.spawn) as spawn:
        tick("sw", store, ledger, runtime, 1)
        actions = tick("sw", store, ledger, runtime, 2)
        assert "master spawn failed: launch refused" in actions
        tick("sw", store, ledger, runtime, DEADLINE + 1)
        tick("sw", store, ledger, runtime, 2 * DEADLINE + 1)
        tick("sw", store, ledger, runtime, 10 * DEADLINE)
    assert spawn.call_count == 3
    assert len([text for text in ledger.notes if "hook" in text]) == 1


def test_manual_master_replacement_cancels_old_startup(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    old = masters(store)[0]
    store.drop_agent("sw", old.name)
    runtime.live.discard(old.name)
    new = replace(old, name="master@a1b2c3-0099", state="working")
    store.put_agent("sw", new)
    runtime.live.add(new.name)
    runtime.registered.add(new.name)
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert len(runtime.masters) == 1
    assert masters(store)[0].name == new.name
    assert store.redis.get(store.key("sw", "master-start")) is None


@pytest.mark.parametrize(("status", "reported"), [("unregistered", False), ("alive", True)])
def test_runtime_distinguishes_hook_registration_from_process_configuration(monkeypatch, status, reported):
    from types import SimpleNamespace

    from scripts import terminate_agent
    from scripts.swarm import live_binding
    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm.store import AgentRecord

    agent = AgentRecord("master@a1b2c3-0001", MASTER, MASTER)
    session = SimpleNamespace(status=status, process=SimpleNamespace(pid=1234))
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [session])
    monkeypatch.setattr(live_binding, "bound_session", lambda agent, items: session)
    monkeypatch.setattr(live_binding, "read", lambda agent, pid: {"hooks": True})
    assert HerdrRuntime().reported(agent) is reported


def test_retry_attaches_original_handoff_transfer_to_the_new_master(store):  # noqa: F811
    from scripts.handoff import transfers
    from scripts.swarm.store import AgentRecord

    old = AgentRecord("master@a1b2c3-0098", MASTER, MASTER, state="finished", seat="master@sw")
    store.put_agent("sw", old)
    original = transfers.record(store, "sw", old, "recycle", "Full handoff", 0)
    store.put_handoff("sw", MASTER, "Full handoff", seat=old.seat)
    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    first = runtime.masters[-1][1]["transfer"]
    assert first["id"] == original["id"]
    assert transfers.get(store, "sw", first["id"])["binding"]["state"] != "live"
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    retry = runtime.masters[-1][1]["transfer"]
    assert retry["retry_of"] == original["id"]
    assert retry["handoff"] == first["handoff"]
    assert retry["successor"] == masters(store)[0].name
    runtime.registered.add(retry["successor"])
    tick("sw", store, ledger, runtime, DEADLINE + 2)
    assert transfers.get(store, "sw", retry["id"])["binding"]["state"] == "live"


def test_retry_capacity_failure_raises_within_second_deadline(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    runtime.full = True
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    tick("sw", store, ledger, runtime, DEADLINE + 2)
    assert not any("hook" in text for text in ledger.notes)
    tick("sw", store, ledger, runtime, 2 * DEADLINE + 1)
    assert any("operator" in text.lower() for text in ledger.notes)
    runtime.full = False
    tick("sw", store, ledger, runtime, 3 * DEADLINE)
    assert len(runtime.masters) == 1


def test_explicit_master_finish_ends_pending_startup_and_preserves_new_handoff(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    old = masters(store)[0]
    store.put_agent("sw", replace(old, state="finished"))
    store.put_handoff("sw", MASTER, "New handoff from the finished master")
    tick("sw", store, ledger, runtime, 2)
    assert len(runtime.masters) == 2
    assert runtime.masters[-1][1]["handoff"] == "New handoff from the finished master"


def test_retry_checks_the_replacement_hook_before_another_launch(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    runtime.registered.add(runtime.masters[-1][0])
    tick("sw", store, ledger, runtime, DEADLINE + 2)
    tick("sw", store, ledger, runtime, 3 * DEADLINE)
    assert len(runtime.masters) == 2
    assert not any("hook" in text for text in ledger.notes)


def test_pending_startup_is_owned_by_the_deadline_check(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    runtime.bindings = lambda agents: {a.name: {"process": False} for a in agents}
    tick("sw", store, ledger, runtime, 2)
    assert len(runtime.masters) == 1
    assert runtime.killed == []
    assert runtime.named == []


def test_master_awaiting_a_restore_decision_is_not_verified_or_reaped(store):  # noqa: F811
    from scripts.swarm.store import AgentRecord

    runtime, ledger = StartupRuntime(), tasks()
    store.put_agent("sw", AgentRecord("master@a1b2c3-0099", MASTER, MASTER, state="awaiting-decision"))
    runtime.bindings = lambda agents: {a.name: {"process": False} for a in agents}
    tick("sw", store, ledger, runtime, 600_000)
    assert masters(store)[0].state == "awaiting-decision"
    assert runtime.masters == []
    assert runtime.closed == []


def test_stale_finished_master_does_not_cancel_the_new_startup(store):  # noqa: F811
    from scripts.swarm.store import AgentRecord

    runtime, ledger = StartupRuntime(), tasks()
    tick("sw", store, ledger, runtime, 1)
    old = AgentRecord("master@a1b2c3-0099", MASTER, MASTER, state="finished")
    store.put_agent("sw", old)
    runtime.stuck.add(old.name)
    tick("sw", store, ledger, runtime, 2)
    tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert len(runtime.masters) == 2


def test_missing_startup_record_still_retries_with_the_original_handoff(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    store.put_handoff("sw", MASTER, "Original handoff")
    tick("sw", store, ledger, runtime, 1)
    store.drop_agent("sw", runtime.masters[-1][0])
    runtime.live.clear()
    actions = tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert "master launch failed, retrying once" in actions
    assert len(runtime.masters) == 2
    assert runtime.masters[-1][1]["handoff"] == "Original handoff"


def test_failed_spawn_waiting_for_capacity_alerts_without_resetting_its_deadline(store):  # noqa: F811
    runtime, ledger = StartupRuntime(), tasks()
    runtime.crash = RuntimeError("launch refused")
    tick("sw", store, ledger, runtime, 1)
    runtime.full = True
    tick("sw", store, ledger, runtime, 2)
    actions = tick("sw", store, ledger, runtime, DEADLINE + 1)
    assert "master startup failed twice, raised to the operator" in actions
    assert any("operator" in text.lower() for text in ledger.notes)


def test_synchronously_registered_master_is_working_and_clears_the_handoff(store):  # noqa: F811
    runtime, ledger = FakeRuntime(), tasks()
    store.put_handoff("sw", MASTER, "Original handoff")
    tick("sw", store, ledger, runtime, 1)
    assert masters(store)[0].state == "working"
    assert store.handoff("sw", MASTER) == ""


def test_the_alert_state_is_saved_before_the_notice(store):  # noqa: F811
    from scripts.swarm import master_start
    from scripts.swarm.store import SwarmError

    class Raising:
        def notify(self, slug, text):
            raise SwarmError("ledger sw: connection reset")

    master_start.save(store, "sw", {"name": "", "task": {}, "attempt": 2, "retry": True, "at": 0})
    with pytest.raises(SwarmError):
        master_start.observe("sw", store.config("sw"), store, Raising(), StartupRuntime(), DEADLINE)
    assert master_start.read(store, "sw")["alerted"] is True


def test_a_refused_master_launch_restores_the_alerted_start_it_began_from(store):  # noqa: F811
    from scripts.swarm import master_start
    from scripts.swarm.tick import SpawnError

    refused = "no hive for eng has room: remote cpu: five minute load 1.17 on 8 CPUs, fits 0 more"
    pending = {"name": "", "task": {"id": MASTER}, "attempt": 2, "retry": True, "alerted": True, "at": 0}
    master_start.save(store, "sw", pending)
    runtime = FakeRuntime(crash=SpawnError(refused, "unavailable"))
    actions = tick("sw", store, tasks(), runtime, master_start.RETRY_MS + 1)
    assert f"the master waits: {refused}" in actions
    assert master_start.read(store, "sw") == pending


@pytest.mark.parametrize("pending", [{}, {"name": "", "task": {"id": MASTER}, "attempt": 1, "at": 7}])
def test_withdraw_puts_back_the_start_a_refused_launch_began_from(store, pending):  # noqa: F811
    from scripts.swarm import master_start

    master_start.save(store, "sw", {"name": "engineer@sw-1", "task": {"id": MASTER}, "attempt": 2, "at": 9})
    master_start.save(store, "other", {"name": "engineer@other-1", "at": 9})
    master_start.withdraw(store, "sw", pending)
    assert master_start.read(store, "sw") == pending
    assert master_start.read(store, "other") == {"name": "engineer@other-1", "at": 9}


def _cannot_say() -> set[str]:
    raise SwarmError("the message store timed out")


@pytest.mark.feature("tick-master-start-keeps-opened-session")
def test_an_automatic_start_that_raises_after_its_session_opened_keeps_its_master_and_starts_no_second(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import master_start

    runtime: Any = StartupRuntime()
    ledger, spawn = tasks(), runtime.spawn

    def opened(*launch: Any) -> None:
        spawn(*launch)
        raise SwarmError("the message store timed out")

    monkeypatch.setattr(runtime, "spawn", opened)
    store.put_handoff("sw", MASTER, "Original handoff")
    store.redis.hset(store.key("sw", "launch-assignments"), MASTER, json.dumps({"harness": "claude"}))
    tick("sw", store, ledger, runtime, 1)
    [record] = masters(store)
    assert (record.state, record.seat, {record.name}) == ("starting", "master@sw", runtime.live)
    assert master_start.read(store, "sw")["name"] == record.name
    assert not store.redis.hexists(store.key("sw", "launch-assignments"), MASTER)
    actions = tick("sw", store, ledger, runtime, 2)
    assert not [action for action in actions if "master spawn failed" in action]
    assert [name for name, _ in runtime.masters] == [record.name]
    runtime.registered.add(record.name)
    tick("sw", store, ledger, runtime, 3)
    assert [(a.name, a.state) for a in masters(store)] == [(record.name, "working")]
    assert (master_start.read(store, "sw"), store.handoff("sw", MASTER)) == ({}, "")


@pytest.mark.feature("tick-master-start-keeps-opened-session")
def test_a_kept_master_that_never_reports_is_ended_at_its_start_deadline_and_the_seat_is_filled_again(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm.master_tick_launch import LIFETIME_MS

    runtime: Any = StartupRuntime()
    ledger, spawn = tasks(), runtime.spawn

    def opened(*launch: Any) -> None:
        spawn(*launch)
        raise SwarmError("the message store timed out")

    with monkeypatch.context() as patched:
        patched.setattr(runtime, "spawn", opened)
        tick("sw", store, ledger, runtime, 1)
    [kept] = masters(store)
    tick("sw", store, ledger, runtime, LIFETIME_MS + 1)
    assert kept.name in runtime.killed
    assert [a.name for a in masters(store)] == [runtime.masters[1][0]]
    assert len(runtime.masters) == 2


@pytest.mark.feature("tick-master-start-keeps-opened-session")
def test_a_failed_automatic_start_keeps_its_master_while_the_runtime_cannot_say_whether_it_lives(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import master_start
    from scripts.swarm.tick import _master

    runtime: Any = StartupRuntime()

    def lost(*_: Any) -> None:
        monkeypatch.setattr(runtime, "live_names", _cannot_say)
        raise SwarmError("herdr down")

    monkeypatch.setattr(runtime, "spawn", lost)
    [said] = _master("sw", store.config("sw"), store, runtime, 1)
    [record] = masters(store)
    assert (record.state, master_start.read(store, "sw")["name"]) == ("starting", record.name)
    assert record.name in said and "herdr down" in said


@pytest.mark.feature("tick-master-start-keeps-opened-session")
def test_an_automatic_start_whose_session_never_opened_leaves_no_master_and_the_next_pass_fills_the_seat(
    store: RedisStore,  # noqa: F811
) -> None:
    runtime: Any = StartupRuntime()
    ledger = tasks()
    runtime.crash = SwarmError("herdr down")
    tick("sw", store, ledger, runtime, 1)
    assert masters(store) == []
    runtime.crash = None
    tick("sw", store, ledger, runtime, 2)
    assert [a.name for a in masters(store)] == [name for name, _ in runtime.masters]
    assert len(runtime.masters) == 1


@pytest.mark.feature("tick-master-start-keeps-opened-session")
@pytest.mark.parametrize("reached", [False, True])
def test_an_automatic_start_that_opened_no_session_leaves_no_master_even_when_the_runtime_cannot_say(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    reached: bool,
) -> None:
    from scripts.swarm import affinity
    from scripts.swarm.tick import SpawnError, _master

    runtime: Any = StartupRuntime()
    room = "no hive for master has room: remote cpu: five minute load 1.17 on 8 CPUs, fits 0 more"

    def refused(*_: Any) -> None:
        monkeypatch.setattr(runtime, "live_names", _cannot_say)
        raise SpawnError(room, "unavailable") if reached else SwarmError("the order could not be closed")

    if reached:
        monkeypatch.setattr(runtime, "spawn", refused)
    else:
        monkeypatch.setattr(affinity, "handed_off", refused)
    _master("sw", store.config("sw"), store, runtime, 1)
    assert (masters(store), runtime.masters) == ([], [])
