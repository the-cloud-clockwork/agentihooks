"""The host steps run the tick wrapper's relay, probes, health, commands, phases, refresh, intent and reboot calls in today's order."""

from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest

import scripts.swarm.cli  # noqa: F401
from scripts.gates import intent_carry
from scripts.hive import sweep
from scripts.inbox import relay
from scripts.storage.errors import StoreSilent
from scripts.swarm import (
    command_runner,
    delivery,
    hive_ledger,
    incidents,
    ledger_client,
    ledger_events,
    ledger_probe,
    ledger_watchdog,
    outage,
    reboot,
    refresh_job,
    timing,
)
from scripts.swarm.health import focus_unclaimed, order_waiting, ordering_dependencies, prompt_backlog, urgent_hold
from scripts.tick import engine, pool, registry, sites
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain
from scripts.tick.steps import PASS, CallStep, actions, budgets, host

pytestmark = pytest.mark.unit


class _State:
    def __init__(self, state: dict[str, object]) -> None:
        self.state = state

    def read(self, domain: Domain, key: str) -> object | None:
        return self.state.get(key) if domain == PASS else None


class _Slots:
    def __init__(self, redis: object) -> None:
        self.refresh_reported = ("refresh reported", redis)


STORE = SimpleNamespace(redis="redis")


def _pass(box: dict[str, Any] | None = None, **extra: object) -> dict[str, Any]:
    state: dict[str, Any] = {
        "slug": "sw",
        "store": STORE,
        "ledger": "ledger",
        "runtime": "runtime",
        "box": {} if box is None else box,
    }
    return state | extra


def _cli(calls: list[tuple[Any, ...]], raises: object = None) -> SimpleNamespace:
    def skip_refused(function: Any, *args: Any) -> list[str]:
        calls.append(("skip", function, *args))
        if function is raises:
            raise RuntimeError("boom")
        return [f"ran {len(calls)}"]

    def intent_pass(*args: Any) -> tuple[str, str]:
        calls.append(("intent", *args))
        return ("view", "checked")

    def phase_steps(*args: Any) -> list[str]:
        calls.append(("phases", *args))
        return ["phase ticked"]

    return SimpleNamespace(
        now_ms=lambda: 7,
        skip_refused=skip_refused,
        _intent_pass=intent_pass,
        _phase_steps=phase_steps,
        _planning_after_phase=lambda *args: calls.append(("after", *args)) or ["planned again"],
        relay=relay,
        refresh_job=refresh_job,
    )


def _run(group: str, calls: list[tuple[Any, ...]], state: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    cli = _cli(calls, state.pop("raises", None))
    loaded: list[str] = []

    def call(function: Any, *args: Any) -> list[str]:
        calls.append(("call", function, *args))
        return [f"ran {len(calls)}"]

    def load(name: str) -> SimpleNamespace:
        loaded.append(name)
        return cli

    monkeypatch.setattr(host, "import_module", load)
    monkeypatch.setattr(timing, "call", call)
    monkeypatch.setattr(host, "LaunchSlots", _Slots)
    monkeypatch.setattr(outage, "providers", lambda *args: calls.append(("providers", *args)))
    monkeypatch.setattr(outage, "share", lambda *args: calls.append(("share", *args)))
    monkeypatch.setattr(hive_ledger, "observe", lambda *args: calls.append(("hive", *args)))
    found = actions(engine.run_group(group, Context(_State(state), Deadline.after(60.0))))
    assert set(loaded) <= {"scripts.swarm.cli"}
    return found


def test_the_host_steps_sit_at_their_sites_in_legacy_order() -> None:
    assert [(step.name, step.group) for step in host.STEPS] == [
        ("inbox relay", "wrapper probes"),
        ("launch slots", "wrapper probes"),
        ("outage probes", "wrapper probes"),
        ("hive ledger", "wrapper probes"),
        ("ledger health", "before"),
        ("ledger stop", "before"),
        ("host pressure", "wrapper health"),
        ("ledger watchdog", "before"),
        ("ledger probe", "before"),
        ("prompt backlog", "wrapper health"),
        ("command runner", "wrapper commands"),
        ("urgent hold", "wrapper phases"),
        ("dependency audit", "wrapper phases"),
        ("planning and phase pass", "wrapper phases"),
        ("planning after phase", "wrapper phases"),
        ("refresh job", "wrapper refresh"),
        ("intent check", "wrapper intent"),
        ("reboot pass", "wrapper reboot"),
        ("outbox migration", "wrapper relay"),
        ("page relay", "wrapper relay"),
        ("tick view", "wrapper view"),
    ]
    registered = [step for wave in registry.waves() for step in wave]
    for step in host.STEPS:
        assert step in registered
        slow = {"hive ledger", "host pressure", "prompt backlog"}
        lane = engine.SLOW if step.name in slow else CallStep.lane
        assert (step.lane, step.budget_s) == (lane, budgets.timing_of(step.name)[0])
    needs = {step.name: step.needs for step in host.STEPS if step.group == "before"}
    assert needs == {
        "ledger health": frozenset(),
        "ledger stop": frozenset({"ledger health"}),
        "ledger watchdog": frozenset({"ledger stop"}),
        "ledger probe": frozenset({"ledger watchdog"}),
    }


def test_the_probes_relay_the_inbox_refresh_slots_and_probe_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    assert _run("wrapper probes", calls, _pass(), monkeypatch) == []
    assert calls == [
        ("call", relay.relay, "redis"),
        ("call", ("refresh reported", "redis"), 7),
        ("providers", STORE, "sw", "runtime", 7),
        ("share", STORE, "sw", 7),
        ("hive", STORE, "sw", 7),
    ]


def test_the_health_steps_return_pressure_and_backlog_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    assert _run("wrapper health", calls, _pass(), monkeypatch) == ["ran 1", "ran 3"]
    assert calls == [
        ("skip", incidents.host_pressure, STORE, "sw"),
        ("call", prompt_backlog.observe, STORE, "sw", 0),
        ("call", sweep.sweep, STORE, 7),
        ("call", sweep.notify_drains, STORE),
    ]


def test_the_before_group_returns_watchdog_then_probe_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    assert _run("before", calls, _pass(), monkeypatch) == ["ran 1", "ran 2"]
    assert calls == [
        ("call", ledger_watchdog.watch, STORE, "sw", "ledger", "runtime"),
        ("call", ledger_probe.observe, STORE, "sw", "ledger", "runtime", 7),
    ]


def test_the_before_group_runs_no_watchdog_or_probe_after_a_ledger_health_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, ...]] = []
    assert _run("before", calls, _pass({"stop": ["Ledger health probe failed"]}), monkeypatch) == []
    assert calls == []


def test_the_prompt_backlog_observes_at_whole_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(timing, "call", lambda *args: calls.append(args))
    cli = SimpleNamespace(now_ms=lambda: 2_000_999)
    host._prompt_backlog(cli, _pass().get)
    assert calls == [(prompt_backlog.observe, STORE, "sw", 2000)]


def test_the_command_runner_consumes_the_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    assert _run("wrapper commands", calls, _pass(), monkeypatch) == ["ran 1"]
    assert calls == [("skip", command_runner.consume, STORE, "sw")]


@pytest.mark.feature("tick-store-timeout-keeps-seats")
def test_a_store_timeout_in_the_command_runner_shuts_no_later_step(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(*args: object) -> list[str]:
        raise StoreSilent("the store did not answer")

    monkeypatch.setattr(command_runner, "consume", silent)
    box: dict[str, Any] = {}
    context = Context(_State(_pass(box)), Deadline.after(60.0))
    line = f"skipped {__name__}.{silent.__qualname__}: its Redis read timed out"
    assert actions(engine.run_group("wrapper commands", context)) == [line]
    assert box == {}


class _Client(ledger_client.LedgerClient):
    def __init__(self, metadata: object) -> None:
        self.found = metadata

    def metadata(self, slug: str) -> object:
        return self.found


def _health(monkeypatch: pytest.MonkeyPatch, healthy: bool, metadata: object) -> tuple[dict[str, Any], list[object]]:
    seen: list[object] = []

    def ledger_health(slug: str, now: int, probe: Any) -> bool:
        seen.extend([slug, now, probe()])
        outage.observe(slug, "ledger", [] if healthy else ["Ledger health probe failed"], now)
        return healthy

    monkeypatch.setattr(outage, "ledger_health", ledger_health)
    box: dict[str, Any] = {}
    _run("before", [], _pass(box, ledger=_Client(metadata)), monkeypatch)
    return box, seen


def test_a_failed_ledger_health_probe_stops_the_tick_through_the_box(monkeypatch: pytest.MonkeyPatch) -> None:
    box, seen = _health(monkeypatch, False, None)
    assert box == {"stop": ["Ledger health probe failed"]}
    assert seen == ["sw", 7, False]


@pytest.mark.feature("swarm-tick-step-isolation")
@pytest.mark.parametrize("cached", [False, True])
def test_a_resting_health_probe_keeps_the_stop_writer_running_until_recovery(
    cached: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    clock = [1_700_000_005.0]
    probes: list[float] = []

    client = _Client(None)
    monkeypatch.setattr(client, "metadata", lambda slug: probes.append(clock[0]) or client.found)
    monkeypatch.setattr(host.ledger_view, "stored", lambda slug: object() if cached else None)
    monkeypatch.setattr(engine.time, "time", lambda: clock[0])
    monkeypatch.setattr(host, "import_module", lambda name: SimpleNamespace(now_ms=lambda: 7))
    steps = tuple(step for step in host.STEPS if step.name in {"ledger health", "ledger stop"})
    boxes: list[dict[str, Any]] = []
    with timing.tick("sw", store):
        for index in range(4):
            start = 1_700_000_000.0 + index * 60.0
            clock[0] = start + 5.0
            token = timing.PASS.set({"pass_id": f"p{index}", "start_ms": start * 1000})
            box: dict[str, Any] = {}
            try:
                if index == 3:
                    client.found = {}
                state = _State(_pass(box, store=store, ledger=client))
                engine.run_group("before", Context(state, Deadline.after(60.0)), steps)
            finally:
                timing.PASS.reset(token)
            boxes.append(box)
            assert timing.step_ends(store, "sw")["ledger stop"] == clock[0]
    stopped = {"stop": ["Ledger health probe failed"]}
    assert boxes == ([{}, {}, {}, {}] if cached else [stopped, stopped, stopped, {}])
    assert probes == [1_700_000_005.0, 1_700_000_185.0]


@pytest.mark.feature("swarm-tick-step-isolation")
def test_a_health_probe_past_its_budget_still_leaves_an_open_outage_stopping_the_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = Event()
    outage.observe("sw", "ledger", ["Ledger health probe failed"], 7)
    monkeypatch.setattr(host.ledger_view, "stored", lambda slug: None)
    monkeypatch.setattr(host, "import_module", lambda name: SimpleNamespace(now_ms=lambda: 7))
    monkeypatch.setattr(CallStep, "budget_s", property(lambda step: 0.1 if step.name == "ledger health" else 5.0))
    client = _Client(None)

    def hang(slug: str) -> object:
        release.wait(30)
        raise RuntimeError("the late probe ended after its pass")

    monkeypatch.setattr(client, "metadata", hang)
    steps = tuple(step for step in host.STEPS if step.name in {"ledger health", "ledger stop"})
    box: dict[str, Any] = {}
    try:
        with pool.running(workers=2, critical_s=8.0, slow_s=8.0):
            context = Context(_State(_pass(box, ledger=client)), Deadline.after(10.0))
            records = {record.name: record for record in engine.run_group("before", context, steps)}
    finally:
        release.set()
    assert records["ledger health"].abandoned
    assert records["ledger stop"].outcome == engine.OK
    assert box == {"stop": ["Ledger health probe failed"]}


def test_a_healthy_ledger_leaves_the_tick_running(monkeypatch: pytest.MonkeyPatch) -> None:
    box, seen = _health(monkeypatch, True, {})
    assert box == {}
    assert seen == ["sw", 7, True]


def test_a_ledger_that_is_no_client_skips_the_health_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outage, "ledger_health", lambda *args: pytest.fail("probed"))
    box: dict[str, Any] = {}
    _run("before", [], _pass(box), monkeypatch)
    assert box == {}


def test_the_phase_steps_observe_the_urgent_hold_and_dependency_audit_then_run_the_planning_and_phase_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, ...]] = []
    box: dict[str, Any] = {}
    state = _pass(box, inbox="inbox", doc="doc")
    assert _run("wrapper phases", calls, state, monkeypatch) == ["phase ticked", "planned again"]
    assert calls == [
        ("call", urgent_hold.observe, STORE, "sw", "doc", 7),
        ("call", ordering_dependencies.observe, STORE, "sw", "doc"),
        ("phases", "inbox", STORE, "sw", "doc", "ledger"),
        ("after", "inbox", STORE, "sw", "ledger", box),
        ("call", focus_unclaimed.observe, STORE, "sw", "doc", 7),
        ("call", order_waiting.observe, STORE, "sw", "doc", 7),
    ]


def test_no_host_step_wraps_the_tick_and_the_reboot_site_holds_only_the_reboot_pass() -> None:
    registered = [step for wave in registry.waves() for step in wave]
    assert "tick call" not in {step.name for step in registered}
    assert "tick call" not in budgets.FLOORS
    assert [step.name for step in engine.group_steps("wrapper reboot")] == ["reboot pass"]


class _Agent:
    def __init__(self, name: str, state: str) -> None:
        self.name, self.state, self.runtime_backend = name, state, "local"


def test_the_relay_migrates_the_outbox_then_relays_live_agents_to_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    live, done = _Agent("a", "working"), _Agent("b", "finished")
    store = SimpleNamespace(redis="redis", agents=lambda slug: [live, done])

    def call(function: Any, *args: Any) -> Any:
        calls.append(("call", function, *args))
        return function(*args) if function == store.agents else ["migrated"]

    monkeypatch.setattr(host, "import_module", lambda name: _cli(calls))
    monkeypatch.setattr(timing, "call", call)
    box: dict[str, Any] = {}
    runtime = SimpleNamespace(live_names=lambda: {"a"})
    state = _pass(box, store=store, inbox="inbox", judging={}, runtime=runtime)
    found = actions(engine.run_group("wrapper relay", Context(sites._GraphView(state, box), Deadline.after(60.0))))
    assert found == []
    assert calls == [
        ("call", delivery.migrate_outbox, store, "sw", "inbox"),
        ("call", store.agents, "sw"),
        ("skip", delivery.relay_to_page, "inbox", "sw", [live], "ledger"),
    ]
    assert box == {"agents": [live], "live": {"a"}}


def test_the_tick_view_keeps_the_view_in_the_box(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    box: dict[str, Any] = {}
    state = _pass(box, inbox="inbox", doc="doc", view="judged")
    assert _run("wrapper view", calls, state, monkeypatch) == []
    assert calls == [("call", ledger_events.tick_view, "inbox", STORE, "sw", "doc", "judged")]
    assert box == {"view": ["ran 1"]}


def test_the_refresh_job_starts_only_on_a_scheduled_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    assert _run("wrapper refresh", calls, _pass(scheduled=False), monkeypatch) == []
    assert calls == []
    assert _run("wrapper refresh", calls, _pass(scheduled=True), monkeypatch) == []
    assert calls == [("call", refresh_job.start, STORE, "sw")]


def test_the_intent_check_keeps_its_judgement_in_its_judging_box(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    box: dict[str, Any] = {}
    judging: dict[str, Any] = {"doc": "judged doc", "config": "judged config"}
    state = _pass(box, inbox="inbox", doc="doc", config="config", judging=judging)
    assert _run("wrapper intent", calls, state, monkeypatch) == []
    assert calls == [
        ("intent", "inbox", STORE, "sw", "judged doc", "ledger", "judged config"),
        ("call", intent_carry.publish, STORE, "sw", "judged doc", 7),
    ]
    assert judging == {"doc": "judged doc", "config": "judged config", "judged": ("view", "checked")}
    assert box == {}


def test_the_intent_check_holds_what_it_raises_in_its_judging_box(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    box: dict[str, Any] = {}
    judging: dict[str, Any] = {}

    def boom(cli: Any, get: Any) -> None:
        calls.append(("boom", cli))
        raise RuntimeError("judge down")

    monkeypatch.setattr(host, "import_module", lambda name: "cli")
    assert host.held(boom, host.JUDGING)(None, {"box": box, host.JUDGING: judging}.get) == []
    assert calls == [("boom", "cli")]
    assert box == {}
    assert isinstance(judging["raised"], RuntimeError)


def test_the_reboot_pass_boots_with_the_fenced_pass_state(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    assert _run("wrapper reboot", calls, _pass(), monkeypatch) == ["ran 1"]
    assert calls == [("skip", reboot.boot_pass, "sw", STORE, "ledger", "runtime", 7)]


def test_a_raising_step_is_held_and_the_rest_of_its_site_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    box: dict[str, Any] = {}
    state = _pass(box, raises=incidents.host_pressure)
    assert _run("wrapper health", calls, state, monkeypatch) == ["ran 3"]
    assert calls == [
        ("skip", incidents.host_pressure, STORE, "sw"),
        ("call", prompt_backlog.observe, STORE, "sw", 0),
        ("call", sweep.sweep, STORE, 7),
        ("call", sweep.notify_drains, STORE),
    ]
    assert list(box) == ["raised", "fallen"]
    assert box["fallen"] == {"host pressure"}
    with pytest.raises(RuntimeError, match="^boom$"):
        host.raise_held(box)


def test_a_held_system_exit_is_raised_again(monkeypatch: pytest.MonkeyPatch) -> None:
    def leave(cli: Any, get: Any) -> Any:
        raise SystemExit(3)

    monkeypatch.setattr(host, "import_module", lambda name: None)
    box: dict[str, Any] = {}
    assert host.held(leave)(None, {"box": box}.get) == []
    with pytest.raises(SystemExit) as raised:
        host.raise_held(box)
    assert raised.value.code == 3


def test_a_held_call_gets_the_swarm_command_module_not_the_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(host, "import_module", lambda name: f"module {name}")
    state = {"box": {}, "slug": "sw"}
    assert host.held(lambda cli, get: seen.append((cli, get("slug"))) or ["done"])("tick", state.get) == ["done"]
    assert seen == [("module scripts.swarm.cli", "sw")]


def test_a_held_call_after_another_steps_held_exception_still_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(host, "import_module", lambda name: "cli")
    box: dict[str, Any] = {"raised": RuntimeError("earlier")}
    assert host.held(lambda cli, get: seen.append(cli) or ["done"])("tick", {"box": box}.get) == ["done"]
    assert seen == ["cli"]


def test_an_empty_box_raises_nothing() -> None:
    assert host.raise_held({}) is None


def test_a_viewed_step_without_a_view_skips_and_says_so(capsys: pytest.CaptureFixture[str]) -> None:
    ran: list[object] = []
    step = host.viewed("stall watch", lambda cli, get: ran.append(cli) or ["ran"])
    line = "skipped stall watch: no step stored the tick view this pass"
    assert step("cli", {"view": None}.get) == [line]
    assert ran == []
    assert capsys.readouterr().err == f"{line}\n"


def test_a_viewed_step_with_a_view_runs_its_call(capsys: pytest.CaptureFixture[str]) -> None:
    step = host.viewed("stall watch", lambda cli, get: [cli, get("view")])
    assert step("cli", {"view": "lookup"}.get) == ["cli", "lookup"]
    assert capsys.readouterr().err == ""


def test_a_failed_pass_logs_the_error_and_records_the_pass_as_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    record: dict[str, Any] = {"outcome": "success"}
    token = timing.PASS.set(record)
    try:
        assert host.failed_pass(RuntimeError("boom")) == ["pass failed: a step raised RuntimeError: boom"]
    finally:
        timing.PASS.reset(token)
    assert record == {"outcome": "error", "error": "RuntimeError: boom", "step": "run_tick", "call": ""}
    assert capsys.readouterr().err.endswith("RuntimeError: boom\n")


def test_a_failed_pass_outside_a_pass_record_still_returns_its_line() -> None:
    assert host.failed_pass(ValueError("x")) == ["pass failed: a step raised ValueError: x"]


def test_a_held_failure_ends_the_pass_and_an_unheld_one_raises_again() -> None:
    held, other = RuntimeError("held"), RuntimeError("other")
    assert host.held_failure(held, {}, {"raised": held}) == ["pass failed: a step raised RuntimeError: held"]
    with pytest.raises(RuntimeError) as raised:
        host.held_failure(other, {"raised": held})
    assert raised.value is other


def test_a_held_redis_error_raises_again_for_the_outage_guard() -> None:
    from scripts.storage.errors import StoreGone as RedisConnectionError

    dropped = RedisConnectionError("dropped")
    with pytest.raises(RedisConnectionError) as raised:
        host.held_failure(dropped, {"raised": dropped})
    assert raised.value is dropped
    with pytest.raises(RedisConnectionError):
        host.end_held({"raised": dropped})


def test_end_held_returns_nothing_raises_a_stop_and_fails_an_error() -> None:
    assert host.end_held({}) == []
    with pytest.raises(SystemExit):
        host.end_held({"raised": SystemExit(2)})
    assert host.end_held({"raised": KeyError("k")}) == ["pass failed: a step raised KeyError: 'k'"]


@pytest.mark.feature("swarm-tick-cached-ledger")
def test_a_cleartext_refusal_fails_the_pass_held_or_not_and_in_the_closing_group() -> None:
    from scripts.swarm_ledger.ledger_link import Cleartext

    refused = Cleartext("a ledger credential off loopback travels only over https")
    line = ["pass failed: a step raised Cleartext: a ledger credential off loopback travels only over https"]
    assert host.held_failure(refused) == line
    assert host.held_failure(refused, {"raised": refused}) == line
    assert host.end_held({"raised": refused}) == line
