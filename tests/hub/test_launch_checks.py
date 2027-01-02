import json
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import swarm_heartbeat
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.memory import open_bus
from scripts.hive import execution_events, execution_stop, join_report, reports
from scripts.hub.launch_checks import HUNG_MS, STOPPING, LaunchChecks
from scripts.swarm import commands, launch_check
from scripts.swarm.pane import PaneObservation
from scripts.swarm.store import AgentRecord
from scripts.swarm.tick import STARTUP_GRACE_MS
from scripts.tick.steps import agents as agents_step
from tests.hub.test_admission import LAUNCH, SLUG, ask
from tests.hub.test_admission import rig as rig
from tests.hub.test_claim_lives import started

SKEWED = 1


@pytest.fixture(autouse=True)
def root_hive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commands, "hive_id", lambda: "root")


@pytest.fixture
def bus() -> Iterator[Any]:
    opened: Any = open_bus(BusConfig())
    yield opened
    opened.close()


def checker(rig: SimpleNamespace, bus: Any, stop: Any = execution_stop.stop) -> LaunchChecks:
    return LaunchChecks(bus, rig.store, rig.admitter, clock=lambda: 0, stop=stop)


def spawned(bus: Any, admitted: dict[str, Any]) -> Envelope:
    event = started(admitted)
    event = replace(event, time=SKEWED, data={**event.data, "claim_revision": 1, "launched_at": SKEWED})
    value = {"state": "started", "claim_revision": 1, "event": event.to_dict()}
    bus.for_swarm(SLUG).state("spoke-work").create("claim", json.dumps(value).encode())
    execution_events.started(bus, event)
    return event


def joined(rig: SimpleNamespace) -> None:
    [agent] = rig.store.agents(SLUG)
    checks = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    join_report.start(rig.store.redis, SLUG, agent, "session", checks, {}, SKEWED)


def stops(bus: Any) -> list[Envelope]:
    subject = execution_stop.stop_subject(SLUG, "hive-a")
    durable = execution_stop.durable(SLUG, "hive-a")
    found = bus.for_swarm(SLUG).stops.consumer(durable, subject, execution_stop.POLICY).fetch(10, 0)
    return [delivery.event for delivery in found]


@pytest.mark.feature("events-launch-check-timing")
def test_admission_starts_a_hub_owned_launch_check(rig: SimpleNamespace) -> None:
    admitted = rig.admitter.admit(SLUG, ask())

    assert launch_check.pending(rig.store, SLUG) == {
        admitted["name"]: {"task": "t1", "at": 7_000, "relaunch": True, "owner": "hub"}
    }


@pytest.mark.feature("events-launch-check-timing")
def test_a_skewed_slow_spawn_is_timed_on_the_hub_clock_from_its_started_record(rig: SimpleNamespace, bus: Any) -> None:
    admitted = rig.admitter.admit(SLUG, ask())
    spawned(bus, admitted)
    checks = checker(rig, bus)

    assert checks.check(SLUG, 800_000) == []
    assert checks.check(SLUG, 859_999) == []
    assert stops(bus) == []

    [action] = checks.check(SLUG, 860_000)

    assert action.startswith(f"stop sent for {admitted['name']} because its launch check failed on hive_join")
    [stop] = stops(bus)
    assert (stop.type, stop.data["name"], stop.data["reason"]) == (
        execution_stop.TYPE,
        admitted["name"],
        "its launch check failed on hive_join",
    )
    report = launch_check.report(rig.store, SLUG, "t1")
    assert (report["state"], report["elapsed_ms"]) == ("failed", 60_000)
    assert launch_check.pending(rig.store, SLUG)[admitted["name"]][STOPPING] == 860_000


@pytest.mark.feature("launch-check-store-error")
def test_the_stop_line_names_the_error_and_duration_of_a_failed_store_check(rig: SimpleNamespace, bus: Any) -> None:
    admitted = rig.admitter.admit(SLUG, ask())
    spawned(bus, admitted)
    [agent] = rig.store.agents(SLUG)
    reason = {
        "error": "TimeoutError",
        "status": None,
        "message": "Timeout reading from socket",
        "duration_ms": 5003,
    }
    passed = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    report = {**passed, "redis_status": False, "pane": False, "errors": {"redis_status": reason}}
    join_report.start(rig.store.redis, SLUG, agent, "session", report, {}, SKEWED)
    checks = checker(rig, bus)
    assert checks.check(SLUG, 800_000) == []

    [action] = checks.check(SLUG, 860_000)

    line = (
        "its launch check failed on hive_redis_status (TimeoutError Timeout reading from socket after 5003 ms), "
        "hive_pane"
    )
    assert action == f"stop sent for {admitted['name']} because {line}; held until its exit"
    [stop] = stops(bus)
    assert stop.data["reason"] == line


def launched_with(rig: SimpleNamespace, bus: Any, *failed: str) -> dict[str, str]:
    """The session environment of an agent whose join report misses ``failed``."""
    admitted = rig.admitter.admit(SLUG, ask())
    spawned(bus, admitted)
    [agent] = rig.store.agents(SLUG)
    passed = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    join_report.start(rig.store.redis, SLUG, agent, "session", {**passed, **dict.fromkeys(failed, False)}, {}, SKEWED)
    return {"AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_AGENT_NAME": agent.name}


def prompted(rig: SimpleNamespace, environ: dict[str, str], at: int) -> None:
    swarm_heartbeat.beat("working", environ, rig.store.redis, at)
    swarm_heartbeat.heard("work your task", environ, rig.store.redis, at)


@pytest.mark.feature("hub-launch-check-spares-working-agent")
def test_a_working_agent_whose_store_checks_failed_is_reported_and_keeps_running(
    rig: SimpleNamespace, bus: Any
) -> None:
    environ = launched_with(rig, bus, "redis_release", "redis_status", "brain")
    name = environ["AGENTIHOOKS_AGENT_NAME"]
    prompted(rig, environ, 801_000)
    swarm_heartbeat.beat("working", environ, rig.store.redis, 859_800)
    checks = checker(rig, bus)
    assert checks.check(SLUG, 800_000) == []

    [action] = checks.check(SLUG, 860_000)

    assert action == (
        f"{name} failed its launch check on hive_redis_release, hive_redis_status, hive_brain; "
        "reported only while working"
    )
    assert stops(bus) == []
    assert [agent.name for agent in rig.store.agents(SLUG)] == [name]
    assert rig.store.claimant(SLUG, "t1") == name
    assert launch_check.pending(rig.store, SLUG) == {}
    report = launch_check.report(rig.store, SLUG, "t1")
    assert (report["state"], report["held"]) == ("failed", True)


@pytest.mark.feature("hub-launch-check-spares-working-agent")
@pytest.mark.parametrize(
    ("failed", "tool_call"),
    [(("redis_status",), None), (("redis_status", "profile"), 859_800), (("ledger_join",), 859_800)],
    ids=["first-prompt-only", "profile-failed-too", "ledger-failed"],
)
def test_a_dead_start_or_another_failed_check_still_stops_the_agent(
    rig: SimpleNamespace, bus: Any, failed: tuple[str, ...], tool_call: int | None
) -> None:
    environ = launched_with(rig, bus, *failed)
    prompted(rig, environ, 801_000)
    if tool_call is not None:
        swarm_heartbeat.beat("working", environ, rig.store.redis, tool_call)
    checks = checker(rig, bus)
    assert checks.check(SLUG, 800_000) == []

    [action] = checks.check(SLUG, 860_000)

    assert action.startswith(f"stop sent for {environ['AGENTIHOOKS_AGENT_NAME']} because its launch check failed on")
    assert len(stops(bus)) == 1


@pytest.mark.feature("hub-launch-check-spares-working-agent")
def test_a_working_agent_on_a_hive_that_writes_no_turn_time_is_kept(rig: SimpleNamespace, bus: Any) -> None:
    environ = launched_with(rig, bus, "redis_status")
    swarm_heartbeat.beat("working", environ, rig.store.redis, 859_800)
    checks = checker(rig, bus)
    assert checks.check(SLUG, 800_000) == []

    [action] = checks.check(SLUG, 860_000)

    assert action.endswith("failed its launch check on hive_redis_status; reported only while working")
    assert stops(bus) == []


@pytest.mark.feature("events-launch-check-timing")
def test_a_started_agent_that_joined_passes_although_its_launch_time_is_unset(rig: SimpleNamespace, bus: Any) -> None:
    admitted = rig.admitter.admit(SLUG, ask())
    spawned(bus, admitted)
    joined(rig)
    checks = checker(rig, bus)

    assert checks.check(SLUG, 7_000 + HUNG_MS) == [f"{admitted['name']} passed its launch check in 0 seconds"]

    [agent] = rig.store.agents(SLUG)
    assert agent.launched_at == 0
    assert launch_check.pending(rig.store, SLUG) == {}
    assert stops(bus) == []


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_a_hung_spawn_is_freed_through_the_real_stop_and_its_task_reopened(rig: SimpleNamespace, bus: Any) -> None:
    admitted = rig.admitter.admit(SLUG, ask())
    execution_events.prepare(bus, SLUG, admitted["name"], admitted["task"]["execution_generation"])
    checks = checker(rig, bus)

    assert checks.check(SLUG, 10_000) == []
    assert checks.check(SLUG, 10_000 + HUNG_MS - 1) == []

    [action] = checks.check(SLUG, 10_000 + HUNG_MS)

    assert action == (
        f"freed {admitted['name']} and reopened t1 because its launch check failed on launched and no hive started it"
    )
    assert rig.store.agents(SLUG) == []
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.rows["t1"]["state"] == "open"
    assert launch_check.pending(rig.store, SLUG) == {}
    assert launch_check.report(rig.store, SLUG, "t1")["misses"] == {
        "launched": {
            "expected": f"a started execution within {HUNG_MS // 1000} seconds of the hive taking it",
            "actual": "none started",
        }
    }


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_a_spawn_the_hive_never_began_is_judged_from_admission(rig: SimpleNamespace, bus: Any) -> None:
    rig.admitter.admit(SLUG, ask())
    checks = checker(rig, bus)

    assert checks.check(SLUG, 7_000 + HUNG_MS - 1) == []
    [action] = checks.check(SLUG, 7_000 + HUNG_MS)

    assert action.startswith("freed ")
    assert rig.rows["t1"]["state"] == "open"


@pytest.mark.feature("hub-pending-admission-preserves-codex-launch")
def test_a_bound_start_that_never_comes_is_freed_at_its_limit_though_the_tick_marked_it(
    rig: SimpleNamespace, bus: Any
) -> None:
    admitted = rig.admitter.admit(SLUG, ask())
    bound = {"harness": "codex", "transport": "app_server"}
    assert rig.store.execution_registry.set_launch(SLUG, admitted["task"]["execution_id"], bound)
    silent = SimpleNamespace(observe=lambda agent: PaneObservation("unknown"))
    states = []
    for now in (7_000 + STARTUP_GRACE_MS, 7_000 + STARTUP_GRACE_MS + 1):
        [agent] = rig.store.agents(SLUG)
        agents_step._watch_remote(SLUG, rig.store, rig.ledger, silent, {}, agent, now)
        states.append(rig.store.agents(SLUG)[0].state)
    assert states == ["starting", "suspect"]

    [action] = checker(rig, bus).check(SLUG, 7_000 + HUNG_MS + 1)

    assert action.startswith(f"freed {admitted['name']} and reopened t1")
    assert rig.store.agents(SLUG) == []
    assert rig.rows["t1"]["state"] == "open"


def unchecked(rig: SimpleNamespace) -> dict[str, Any]:
    """An admission that recorded its agent and ended before it wrote the agent's launch check."""
    admitted = rig.admitter.admit(SLUG, ask())
    launch_check.forget(rig.store, SLUG, admitted["name"])
    return admitted


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_an_admitted_session_left_without_a_check_is_ended_past_the_launch_limit(
    rig: SimpleNamespace, bus: Any
) -> None:
    admitted = unchecked(rig)
    rig.store.release(SLUG, "t1", admitted["name"])
    checks = checker(rig, bus)

    assert checks.check(SLUG, 7_000 + HUNG_MS - 1) == []
    assert [agent.name for agent in rig.store.agents(SLUG)] == [admitted["name"]]

    [action] = checks.check(SLUG, 7_000 + HUNG_MS)

    assert action == (
        f"freed {admitted['name']} and reopened t1 because its launch check failed on launched and no hive started it"
    )
    assert rig.store.agents(SLUG) == []
    assert {seat: agent.state for seat, agent in rig.store.execution_occupants(SLUG).items()} == {"eng-1@sw": "ended"}
    assert (rig.rows["t1"]["state"], rig.rows["t1"]["claimed_by"]) == ("open", "")
    assert launch_check.pending(rig.store, SLUG) == {}


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_an_unchecked_session_its_hive_is_preparing_keeps_a_full_window(rig: SimpleNamespace, bus: Any) -> None:
    admitted = unchecked(rig)
    execution_events.prepare(bus, SLUG, admitted["name"], admitted["task"]["execution_generation"])
    checks = checker(rig, bus)
    seen = 7_000 + HUNG_MS

    assert checks.check(SLUG, seen) == []
    assert checks.check(SLUG, seen + HUNG_MS - 1) == []
    assert [agent.name for agent in rig.store.agents(SLUG)] == [admitted["name"]]
    assert rig.rows["t1"]["state"] == "claimed"

    [action] = checks.check(SLUG, seen + HUNG_MS)

    assert action == (
        f"freed {admitted['name']} and reopened t1 because its launch check failed on launched and no hive started it"
    )


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_a_session_left_without_a_check_that_cannot_be_read_holds_back_no_waiting_check(
    rig: SimpleNamespace, bus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    unchecked(rig)
    waiting = rig.admitter.admit(SLUG, ask(task="t2", lane="ci"))
    checks = checker(rig, bus)

    def unreadable(slug: str, agent: AgentRecord, now: int) -> bool:
        raise ConnectionError("bus gone")

    monkeypatch.setattr(checks, "_unchecked", unreadable)
    with pytest.raises(ConnectionError):
        checks.check(SLUG, 7_000 + HUNG_MS)

    assert waiting["name"] not in [agent.name for agent in rig.store.agents(SLUG)]


@pytest.mark.feature("events-launch-check-hung-spawn")
@pytest.mark.parametrize("sign", ["started", "listed", "no pending life"])
def test_an_unchecked_session_that_runs_or_has_no_pending_life_is_never_taken_on(
    rig: SimpleNamespace, bus: Any, sign: str
) -> None:
    admitted = unchecked(rig)
    if sign == "started":
        spawned(bus, admitted)
    elif sign == "listed":
        report = {"names": [admitted["name"]], "observed_at": 10_000}
        rig.store.redis.set(reports.key("hive-a"), json.dumps(report))
    else:
        rig.store.cancel_pending_life(SLUG, "t1")

    assert checker(rig, bus).check(SLUG, 7_000 + 3 * HUNG_MS) == []

    assert launch_check.pending(rig.store, SLUG) == {}
    assert [agent.name for agent in rig.store.agents(SLUG)] == [admitted["name"]]
    assert rig.rows["t1"]["state"] == "claimed"
    assert stops(bus) == []


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_a_late_launch_report_after_the_verdict_revives_nothing(rig: SimpleNamespace, bus: Any) -> None:
    rig.admitter.admit(SLUG, ask())
    checker(rig, bus).check(SLUG, 7_000 + HUNG_MS)

    assert rig.admitter.launched(SLUG, ask(launch=LAUNCH)) is False

    assert rig.store.agents(SLUG) == []
    assert launch_check.pending(rig.store, SLUG) == {}
    assert rig.rows["t1"]["state"] == "open"


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_a_redelivered_offer_after_a_free_never_answers_the_dropped_admission(rig: SimpleNamespace, bus: Any) -> None:
    stale = rig.admitter.admit(SLUG, ask())
    checker(rig, bus).check(SLUG, 7_000 + HUNG_MS)

    again = rig.admitter.admit(SLUG, ask())

    assert again is None or again.get("name") != stale["name"]
    assert again is None or again["name"] in rig.store.listed(SLUG)
    assert stale["name"] not in rig.store.listed(SLUG)


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_a_raising_stop_keeps_the_check_and_sends_again_one_deadline_later(rig: SimpleNamespace, bus: Any) -> None:
    admitted = rig.admitter.admit(SLUG, ask())
    spawned(bus, admitted)
    calls: list[int] = []

    def refused(bus: Any, slug: str, agent: AgentRecord, reason: str) -> str:
        calls.append(len(calls))
        if len(calls) == 1:
            raise ConnectionError("bus gone")
        return execution_stop.stop(bus, slug, agent, reason)

    checks = checker(rig, bus, refused)
    checks.check(SLUG, 0)
    with pytest.raises(ConnectionError):
        checks.check(SLUG, 60_000)

    assert launch_check.pending(rig.store, SLUG)[admitted["name"]][STOPPING] == 60_000
    assert checks.check(SLUG, 119_999) == []
    [action] = checks.check(SLUG, 120_000)

    assert action.startswith(f"stop sent for {admitted['name']}")
    assert len(stops(bus)) == 1
    assert launch_check.report(rig.store, SLUG, "t1")["at"] == 60_000


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_a_sent_stop_holds_the_check_until_the_exit_drops_the_agent(rig: SimpleNamespace, bus: Any) -> None:
    admitted = rig.admitter.admit(SLUG, ask())
    spawned(bus, admitted)
    checks = checker(rig, bus)
    checks.check(SLUG, 0)
    checks.check(SLUG, 60_000)

    assert checks.check(SLUG, 90_000) == []
    assert admitted["name"] in launch_check.pending(rig.store, SLUG)

    rig.store.drop_agent(SLUG, admitted["name"])

    assert checks.check(SLUG, 90_000) == []
    assert launch_check.pending(rig.store, SLUG) == {}


def hung_with_report(rig: SimpleNamespace, bus: Any, listed: bool) -> tuple[str, str]:
    admitted = rig.admitter.admit(SLUG, ask())
    name = admitted["name"]
    execution_events.prepare(bus, SLUG, name, admitted["task"]["execution_generation"])
    names = ["other", name] if listed else ["other"]
    rig.store.redis.set(reports.key("hive-a"), json.dumps({"names": names, "observed_at": 10_000}))
    checks = checker(rig, bus)
    checks.check(SLUG, 10_000)
    [action] = checks.check(SLUG, 10_000 + HUNG_MS)
    return name, action


@pytest.mark.feature("events-launch-check-live-agent")
def test_a_hung_verdict_keeps_a_live_agent_whose_started_record_is_missing(rig: SimpleNamespace, bus: Any) -> None:
    name, action = hung_with_report(rig, bus, listed=True)

    assert action == f"kept {name} on t1: its launch check failed on launched, but hive hive-a lists it"
    assert [(agent.name, agent.seat) for agent in rig.store.agents(SLUG)] == [(name, "eng-1@sw")]
    assert {seat: agent.name for seat, agent in rig.store.execution_occupants(SLUG).items()} == {"eng-1@sw": name}
    assert rig.store.claimant(SLUG, "t1") == name
    assert rig.rows["t1"]["state"] == "claimed"
    assert launch_check.pending(rig.store, SLUG) == {}
    assert launch_check.report(rig.store, SLUG, "t1")["state"] == "failed"
    assert checker(rig, bus).check(SLUG, 10_000 + 2 * HUNG_MS) == []
    assert [agent.name for agent in rig.store.agents(SLUG)] == [name]
    assert stops(bus) == []


@pytest.mark.feature("events-launch-check-live-agent")
def test_a_hung_verdict_frees_an_agent_its_hive_report_leaves_out(rig: SimpleNamespace, bus: Any) -> None:
    name, action = hung_with_report(rig, bus, listed=False)

    assert action == f"freed {name} and reopened t1 because its launch check failed on launched and no hive started it"
    assert rig.store.agents(SLUG) == []
    assert rig.rows["t1"]["state"] == "open"


@pytest.mark.feature("events-launch-check-tick-filter")
def test_the_tick_leaves_a_hub_owned_launch_check_to_the_hub(rig: SimpleNamespace) -> None:
    from scripts.tick.steps import observe

    admitted = rig.admitter.admit(SLUG, ask())
    entry = {"task": "t1", "at": 7_000, "relaunch": True, "owner": "hub"}
    rig.store.redis.hset(rig.store.key(SLUG, "launch-checks"), admitted["name"], json.dumps(entry))

    def retire(agent: AgentRecord, homes: tuple[Any, ...] = ()) -> bool:
        raise AssertionError(f"the tick retired hub owned {agent.name}")

    runtime = SimpleNamespace(bindings=lambda agents: {}, retire=retire, live_names=lambda: set[str]())

    assert observe._launch_checks(SLUG, rig.store, rig.ledger, runtime, rig.rows, {}, 10**9) == []

    assert launch_check.pending(rig.store, SLUG) == {admitted["name"]: entry}
    assert rig.store.agents(SLUG)[0].name == admitted["name"]


@pytest.mark.feature("events-launch-placement")
def test_a_launch_report_writes_the_overlays_and_profile_decision_the_hive_placed(rig: SimpleNamespace) -> None:
    rig.admitter.admit(SLUG, ask())
    decision = {"validation": {"state": "pending"}, launch_check.HOST_OVERLAYS: ["engineer", "frontend"]}
    launch = {**LAUNCH, "overlays": ["frontend"], "profile_decision": decision}

    assert rig.admitter.launched(SLUG, ask(launch=launch)) is True

    [agent] = rig.store.agents(SLUG)
    assert (agent.overlays, agent.profile_decision) == (["frontend"], decision)
    assert launch_check.expected(agent) == ["engineer", "frontend"]


@pytest.mark.feature("hub-launch-report-timing")
@pytest.mark.parametrize("outcome", ["saved", "refused", "error"])
def test_a_launch_report_times_its_reads_and_single_ordered_save(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], outcome: str
) -> None:
    from scripts.events.bus import SERVE_WAITED_MS
    from scripts.inbox import record_waits

    admitted = rig.admitter.admit(SLUG, ask())
    capsys.readouterr()
    clock = [7_000]
    calls: list[str] = []
    occupant = SimpleNamespace(name=admitted["name"], execution_id="execution", launch_timings={})

    def step(name: str, duration: int, result: Any) -> Any:
        calls.append(name)
        clock[0] += duration
        if name == "save":
            assert record_waits.CLAIM.get() is not None
            totals = record_waits.TOTALS.get()
            assert totals is not None
            totals["lock"] = (0.003, 1)
            if outcome == "error":
                raise RuntimeError("save failed")
        return result

    held = json.dumps({"hive": "hive-a", "name": occupant.name, "task": {"seat": "eng-1@sw"}})
    monkeypatch.setattr(rig.admitter, "clock", lambda: clock[0])
    monkeypatch.setattr(rig.store.redis, "get", lambda key: step("admission", 2, held))
    monkeypatch.setattr(rig.store, "execution_occupants", lambda slug: step("occupant", 3, {"eng-1@sw": occupant}))
    monkeypatch.setattr(rig.store.execution_registry, "set_launch", lambda *args: step("save", 5, outcome == "saved"))
    monkeypatch.setattr(rig.store.redis, "set", lambda *args: step("folder", 7, None))
    monkeypatch.setattr(rig.store.redis, "hdel", lambda *args: step("assignment", 11, 0))
    token = SERVE_WAITED_MS.set(17)
    try:
        if outcome == "error":
            with pytest.raises(RuntimeError, match="save failed"):
                rig.admitter.launched(SLUG, ask(launch=LAUNCH))
        else:
            assert rig.admitter.launched(SLUG, ask(launch=LAUNCH)) is (outcome == "saved")
    finally:
        SERVE_WAITED_MS.reset(token)
    assert calls == ["admission", "occupant", "save"] + (["folder", "assignment"] if outcome == "saved" else [])
    captured = capsys.readouterr()
    lines = (captured.out + captured.err).splitlines()
    assert len(lines) == 1
    line = lines[0]
    assert f"hub: launch report swarm={SLUG} task=t1 hive=hive-a outcome={outcome}" in line
    assert f"queue_ms=17 elapsed_ms={45 if outcome == 'saved' else 27}" in line
    assert "admission=2 occupant=3" in line
    assert "process_id=" in line and "native_thread_id=" in line
    assert '"lock":[3,1]' in line
    if outcome == "saved":
        assert "save=5 folder=7 assignment=11" in line
    elif outcome == "error":
        assert "rest=5" in line
    else:
        assert "save=5" in line


@pytest.mark.feature("agent-look-keeps-start-report")
def test_verification_keeps_a_start_report_saved_after_its_agent_read(rig: SimpleNamespace) -> None:
    from scripts.tick.steps import observe

    admitted = rig.admitter.admit(SLUG, ask())
    launch_check.forget(rig.store, SLUG, admitted["name"])
    decision = {"validation": {"state": "pending"}, "host_overlays": ["engineer", "frontend"]}
    launch = {**LAUNCH, "overlays": ["frontend"], "profile_decision": decision}
    order: list[str] = []

    def bindings(agents: list[AgentRecord]) -> dict[str, dict[str, Any]]:
        [agent] = agents
        assert agent.name == admitted["name"]
        assert not agent.harness and not agent.profile_decision
        order.append("read")
        assert rig.admitter.launched(SLUG, ask(launch=launch)) is True
        assert rig.store.execution(SLUG, agent.execution_id).profile_decision == decision
        order.append("report")
        return {agent.name: {**LAUNCH, "hooks": True}}

    runtime = SimpleNamespace(bindings=bindings, live_names=lambda: {admitted["name"]})
    assert observe._verify(SLUG, rig.store, rig.ledger, runtime, rig.rows, 8_000) == []
    order.append("verified")
    [saved] = rig.store.agents(SLUG)
    assert order == ["read", "report", "verified"]
    assert saved.profile_decision == decision
    assert saved.overlays == ["frontend"]
    assert {field: getattr(saved, field) for field in LAUNCH} == LAUNCH


@pytest.mark.feature("agent-look-keeps-start-report")
@pytest.mark.parametrize("refusal", ["admission", "hive", "occupant", "execution"])
def test_a_refused_launch_report_names_its_reason_once(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], refusal: str
) -> None:
    rig.admitter.admit(SLUG, ask())
    if refusal == "admission":
        rig.store.redis.delete(rig.admitter._key(SLUG, ask()))
    elif refusal == "hive":
        key = rig.admitter._key(SLUG, ask())
        held = json.loads(rig.store.redis.get(key))
        held["hive"] = "other"
        rig.store.redis.set(key, json.dumps(held))
    elif refusal == "occupant":
        monkeypatch.setattr(rig.store, "execution_occupants", lambda slug: {})
    else:
        monkeypatch.setattr(rig.store.execution_registry, "set_launch", lambda *args: False)
    capsys.readouterr()

    assert rig.admitter.launched(SLUG, ask(launch=LAUNCH)) is False

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert "outcome=refused" in lines[0]
    assert f"reason={refusal}" in lines[0]


@pytest.mark.feature("agent-look-keeps-start-report")
def test_the_start_report_fresh_check_is_registered_and_passes() -> None:
    from scripts.feature_checks import agent_look_keeps_start_report
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["agent-look-keeps-start-report"] is agent_look_keeps_start_report.kept
    assert agent_look_keeps_start_report.kept()


@pytest.mark.feature("agent-look-keeps-start-report")
def test_the_start_report_fresh_check_rejects_the_stale_whole_record_write(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import agent_look_keeps_start_report
    from scripts.swarm.execution import ExecutionRegistry

    def stale(registry: ExecutionRegistry, slug: str, before: AgentRecord, after: AgentRecord) -> AgentRecord:
        registry.put(slug, after)
        return after

    monkeypatch.setattr(ExecutionRegistry, "observe", stale)
    assert not agent_look_keeps_start_report.kept()


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_the_hub_registry_polls_launch_checks_on_the_real_stop(rig: SimpleNamespace, bus: Any) -> None:
    from scripts.hub import registry

    rig.admitter.admit(SLUG, ask())
    found = {reactor.name: reactor for reactor in registry.configured(bus, lambda: 10**9)}
    reactor = found["launch-checks"]
    assert (reactor.subject, reactor.singleton) == ("swarm.*.launch-checks.requested", True)
    poll: Any = reactor.poll
    poll.__self__._store, poll.__self__._admission = rig.store, rig.admitter

    poll(lambda: True)

    assert rig.store.agents(SLUG) == []
    assert rig.rows["t1"]["state"] == "open"
