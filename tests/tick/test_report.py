"""The report steps run the tick wrapper's event, watch, findings, metrics, wake, snapshot, heartbeat and status calls."""

import os
from collections.abc import Mapping
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

import scripts.swarm.cli  # noqa: F401
from scripts.gates import progress, quiet
from scripts.inbox import wake
from scripts.swarm import (
    bottleneck_status,
    dispatcher,
    doc_report,
    done_gate,
    ledger_events,
    metrics,
    overrun,
    ready,
    reaper,
    snapshot_job,
    stall_watch,
    tick_heartbeat,
    timing,
    waits,
)
from scripts.tick import cpu_worker, engine, registry
from scripts.tick.adapters.fakes import fake_tools
from scripts.tick.adapters.host import JobHost
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain
from scripts.tick.steps import PASS, CallStep, actions, actions_of, budgets, declared_keys, host, report

pytestmark = pytest.mark.unit

STORE = SimpleNamespace(redis="redis")
DOC = {"tasks": ["t"], "_meta": {"events": ["e"], "stamps": {"s": 1}}}
CONFIG = SimpleNamespace(repo="/repo", watchdog_address="wd", merge_groups=2)
REREAD = ("reread", "view", "redis")
AGENTS = [SimpleNamespace(name="b", runtime_backend="remote"), SimpleNamespace(name="c", runtime_backend="local")]


class _State:
    def __init__(self, state: dict[str, object]) -> None:
        self.state = state

    def read(self, domain: Domain, key: str) -> object | None:
        return self.state.get(key) if domain == PASS else None


class _Runtime:
    def __init__(self) -> None:
        self.retired: list[tuple[object, object]] = []

    def live_names(self) -> set[str]:
        return {"a"}

    def retire(self, agent: object, homes: object) -> None:
        self.retired.append((agent, homes))


def _pass(box: dict[str, Any] | None = None, **extra: object) -> dict[str, Any]:
    state: dict[str, Any] = {
        "slug": "sw",
        "store": STORE,
        "ledger": "ledger",
        "runtime": _Runtime(),
        "inbox": "inbox",
        "doc": DOC,
        "config": CONFIG,
        "view": "view",
        "rows": "rows",
        "agents": AGENTS,
        "box": {} if box is None else box,
    }
    return state | extra


def _run(group: str, calls: list[tuple[Any, ...]], state: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    def skip_refused(function: Any, *args: Any) -> list[str]:
        calls.append(("skip", function, *args))
        return [f"ran {len(calls)}"]

    def call(function: Any, *args: Any) -> list[str]:
        calls.append(("call", function, *args))
        return [f"ran {len(calls)}"]

    cli = SimpleNamespace(
        now_ms=lambda: 7,
        skip_refused=skip_refused,
        _publish_tick_status=lambda *args: calls.append(("publish", *args)),
        wake=wake,
        snapshot_job=snapshot_job,
    )
    monkeypatch.setattr(host, "import_module", lambda name: cli)
    monkeypatch.setattr(timing, "call", call)
    monkeypatch.setattr(ready, "Pass", lambda *args, **kwargs: ("pass", *args, kwargs))
    monkeypatch.setattr(ledger_events, "fresh_reader", lambda earlier, cache=None: ("reread", earlier, cache))
    monkeypatch.setattr(stall_watch, "Watch", lambda *args, **kwargs: ("stall watch", args, kwargs))
    monkeypatch.setattr(stall_watch, "ready_lanes", lambda *args: ("lanes", *args))
    monkeypatch.setattr(overrun, "Watch", lambda *args: ("overrun watch", *args))
    monkeypatch.setattr(metrics.metrics_swarm, "TickInput", lambda *args: ("input", *args))
    monkeypatch.setattr(wake, "window_ms", lambda environ: ("window", environ is os.environ))
    monkeypatch.setattr(reaper, "scratch_homes", lambda slug, task: ("homes", slug, task))
    monkeypatch.setattr(tick_heartbeat, "write", lambda *args: calls.append(("heartbeat", *args)))

    def health_gather(request: Mapping[str, object]) -> object:
        calls.append(
            (
                "health gather",
                request["config"],
                request["tasks"],
                request["events"],
                request["view"],
                request["stamps"],
            )
        )
        return SimpleNamespace(snapshot="snapshot")

    def health_apply(request: Mapping[str, object]) -> object:
        calls.append(("health apply", request["found"]))
        return ["health finding"]

    def health_worker(name: str, payload: Any, deadline: Deadline) -> cpu_worker.Reply:
        calls.append(("health worker", name, payload))
        return cpu_worker.Reply(["raw finding"], 1, 0.0)

    tools = replace(fake_tools(), host=JobHost({}, {"health gather": health_gather, "health apply": health_apply}))
    monkeypatch.setattr(cpu_worker.WORKER, "run", health_worker)
    report_steps = (*report.STEPS, next(step for step in registry.steps() if step.name == "progress heads"))
    return actions(engine.run_group(group, Context(_State(state), Deadline.after(60.0), tools), steps=report_steps))


def test_the_report_steps_sit_at_their_sites_in_legacy_order() -> None:
    assert [(step.name, step.group) for step in report.STEPS] == [
        ("ledger event pass", "wrapper events"),
        ("done recheck", "wrapper events"),
        ("progress checks", "wrapper events"),
        ("waits end", "wrapper events"),
        ("merge pass", "wrapper events"),
        ("stall watch", "wrapper events"),
        ("overrun pass", "wrapper events"),
        ("quiet pass", "wrapper events"),
        ("doc report", "wrapper events"),
        ("priorities sweep", "wrapper events"),
        ("health findings", "wrapper events"),
        ("findings pass", "wrapper events"),
        ("metrics record", "wrapper metrics"),
        ("bottleneck status", "wrapper metrics"),
        ("inbox wake", "wrapper metrics"),
        ("snapshot job", "wrapper metrics"),
        ("last tick", "closing"),
        ("heartbeat", "closing"),
        ("status publish", "closing"),
    ]
    registered = [step for wave in registry.waves() for step in wave]
    for step in report.STEPS:
        assert step in registered
        assert step.budget_s == budgets.timing_of(step.name)[0]


def test_the_ledger_github_findings_and_metrics_steps_run_in_the_slow_lane() -> None:
    lanes = {step.name: step.lane for step in report.STEPS}
    assert {name for name, lane in lanes.items() if lane == engine.SLOW} == {
        "ledger event pass",
        "done recheck",
        "progress checks",
        "doc report",
        "priorities sweep",
        "health findings",
        "findings pass",
        "metrics record",
        "bottleneck status",
        "inbox wake",
    }
    assert {lane for lane in lanes.values() if lane != engine.SLOW} == {CallStep.lane, report.CLOSING}


def test_a_call_step_keeps_the_lane_it_is_given() -> None:
    call = host.held(lambda cli, get: None)
    assert CallStep("heartbeat", "g", call).lane == "tick"
    assert CallStep("heartbeat", "g", call, lane=engine.SLOW).lane == "slow"


def test_the_event_steps_run_their_passes_with_the_pass_state(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    box: dict[str, Any] = {"live": {"a", "b"}}
    monkeypatch.setattr(progress, "origin", lambda path: ("origin", path))
    found = _run("wrapper events", calls, _pass(box), monkeypatch)
    deadline = calls[4][-1]
    assert isinstance(deadline, Deadline)
    assert found == [f"ran {n}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 14, 15)]
    assert calls[:5] == [
        ("skip", ledger_events.event_pass, "inbox", STORE, "sw", DOC, "ledger", 7, "view"),
        ("skip", done_gate.recheck_pass, STORE, "sw", DOC, "ledger", 7, "view"),
        ("skip", progress.checks_pass, "redis", "sw", ["t"], "view", 7),
        ("skip", waits.end_pass, STORE, "sw", "rows", "inbox", "view", 7, REREAD),
        (
            "skip",
            ready.merge_pass,
            ("pass", STORE, "sw", "ledger", "view", REREAD, 7, {"room": ready.Room(2)}),
            "rows",
            deadline,
        ),
    ]
    assert calls[7:] == [
        ("skip", quiet.quiet_pass, STORE, "sw", "rows", 7),
        ("skip", doc_report.report_pass, "inbox", "ledger", "sw", ["t"], 7, "wd"),
        ("skip", dispatcher.priorities, STORE, "sw", DOC, "ledger", "view", 7),
        ("health gather", CONFIG, ["t"], ["e"], "view", {"s": 1}),
        ("health worker", cpu_worker.HEALTH, "snapshot"),
        ("health apply", ["raw finding"]),
        ("skip", ledger_events.findings_pass, "inbox", STORE, "sw", ["health finding"], DOC),
        ("skip", progress.heads_pass, "redis", "sw", ["t"], "view", 7, ("origin", "/repo")),
    ]
    assert box == {"live": {"a", "b"}, "health attempted": True, "found": ["health finding"]}


@pytest.mark.feature("merge-pass-queue-group-limit")
def test_the_merge_pass_step_builds_its_room_from_the_swarm_merge_group_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_events, "fresh_reader", lambda earlier, cache=None: ("reread", earlier, cache))
    cli = SimpleNamespace(now_ms=lambda: 7, skip_refused=lambda function, *args: (function, *args))
    config = SimpleNamespace(merge_groups=3)
    called = report._merge_pass(cli, _pass(config=config).get)  # pyright: ignore[reportPrivateUsage]
    assert (called[0], called[2]) == (ready.merge_pass, "rows")
    run = called[1]
    assert (run.store, run.slug, run.ledger, run.github, run.reread, run.now_ms) == (
        STORE,
        "sw",
        "ledger",
        "view",
        REREAD,
        7,
    )
    assert run.room == ready.Room(3)
    step = next(step for step in report.STEPS if step.name == "merge pass")
    assert "config" in declared_keys(step.reads)


def test_the_health_findings_read_no_tasks_or_events_from_an_empty_doc(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    jobs: list[tuple[Any, ...]] = []
    deadline = Deadline.after(10)

    def run(request: dict[str, Any], *, deadline: Deadline) -> Any:
        calls.append(request)
        return SimpleNamespace(snapshot="snapshot") if request["job"] == "health gather" else ["f"]

    tools = SimpleNamespace(host=SimpleNamespace(run=run), coordination=object(), inbox=object())
    monkeypatch.setattr(cpu_worker.WORKER, "run", lambda *args: jobs.append(args) or cpu_worker.Reply([], 1, 0.0))
    box: dict[str, Any] = {}
    assert report._health_findings(SimpleNamespace(), _pass(box, doc={}, tools=tools, deadline=deadline).get) is None
    assert calls[0]["job"] == "health gather"
    assert calls[0]["tasks"] == calls[0]["events"] == []
    assert calls[0]["stamps"] == {}
    assert calls[0]["config"] is CONFIG
    assert calls[0]["view"] == "view"
    assert calls[1]["job"] == "health apply"
    assert jobs == [(cpu_worker.HEALTH, "snapshot", deadline)]
    assert box == {"health attempted": True, "found": ["f"]}


def test_the_stall_and_overrun_watches_share_the_live_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    state = _pass({"live": {"a", "b"}})
    _run("wrapper events", calls, state, monkeypatch)
    stall, overrun_call = calls[5], calls[6]
    assert (stall[0], stall[1], stall[3]) == ("skip", stall_watch.stall_pass, DOC)
    name, args, kwargs = stall[2]
    assert name == "stall watch"
    assert args[:5] == (STORE, "sw", "ledger", "view", frozenset({"a", "b"}))
    assert args[6:] == (("lanes", "sw", STORE, "ledger", DOC, 7), 7)
    assert kwargs == {"reread": REREAD}
    assert (overrun_call[0], overrun_call[1], overrun_call[3]) == ("skip", overrun.overrun_pass, DOC)
    watch = overrun_call[2]
    assert watch[:5] == ("overrun watch", STORE, "sw", "ledger", frozenset({"a", "b"}))
    assert watch[6] == 7
    agent = SimpleNamespace(task="t9")
    args[5](agent)
    watch[5](agent)
    assert state["runtime"].retired == [(agent, ("homes", "sw", "t9")), (agent, ("homes", "sw", "t9"))]


def test_the_metrics_steps_record_wake_and_start_the_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    box: dict[str, Any] = {"found": ["f"]}
    redis = SimpleNamespace(set=lambda key, value: calls.append(("set", key, value)))
    store = SimpleNamespace(redis=redis, key=lambda slug, mark: f"{slug}/{mark}")
    found = _run("wrapper metrics", calls, _pass(box, store=store, count=5), monkeypatch)
    assert found == ["ran 1", "ran 2", "ran 3", "started automatic snapshot"]
    callback = calls[0][-1][-1]
    assert callback.func is report.metrics_process.report
    assert isinstance(callback.keywords["deadline"], Deadline)
    assert calls == [
        ("call", metrics.record_pass, "sw", 7, 5, os.environ, ("input", store, DOC, ["f"], "view", "ledger", callback)),
        ("skip", bottleneck_status.refresh, "sw", store, 7),
        ("skip", wake.maintenance, "inbox", "sw", AGENTS, 7, ("window", True)),
        ("call", snapshot_job.start, store, "sw", 7, os.environ),
    ]
    assert box == {"found": ["f"]}


def test_the_snapshot_step_returns_no_line_when_no_job_started(monkeypatch: pytest.MonkeyPatch) -> None:
    step = next(step for step in report.STEPS if step.name == "snapshot job")
    store = SimpleNamespace()
    box: dict[str, Any] = {}
    cli = SimpleNamespace(now_ms=lambda: 7, snapshot_job=snapshot_job)
    monkeypatch.setattr(host, "import_module", lambda name: cli)
    monkeypatch.setattr(timing, "call", lambda function, *args: False)
    assert step.writes == {actions_of("snapshot job")}
    assert step.call(None, {"box": box, "store": store, "slug": "sw"}.get) == []
    assert box == {}


def test_the_watches_and_findings_declare_the_steps_they_need() -> None:
    needs = {step.name: step.needs for step in report.STEPS if step.needs}
    viewed = frozenset({"tick view"})
    assert needs == {
        "ledger event pass": viewed,
        "done recheck": viewed,
        "progress checks": viewed,
        "waits end": viewed,
        "merge pass": viewed,
        "stall watch": viewed | {"live agents"},
        "overrun pass": frozenset({"live agents"}),
        "priorities sweep": viewed,
        "health findings": viewed,
        "findings pass": frozenset({"health findings"}),
        "metrics record": frozenset({"health findings"}),
        "inbox wake": frozenset({"page relay"}),
        "status publish": frozenset({"health findings"}),
    }
    assert {step.name: step.needs for step in host.STEPS if step.needs} == {
        "ledger stop": frozenset({"ledger health"}),
        "ledger watchdog": frozenset({"ledger stop"}),
        "ledger probe": frozenset({"ledger watchdog"}),
        "planning after phase": frozenset({"planning and phase pass"}),
        "tick view": frozenset({"view wait"}),
    }
    assert CallStep("heartbeat", "g", host.held(lambda cli, get: None)).needs == frozenset()


def _closing_store(calls: list[tuple[Any, ...]]) -> SimpleNamespace:
    redis = SimpleNamespace(
        set=lambda key, value: calls.append(("set", key, value)),
        delete=lambda key: calls.append(("delete", key)),
        get=lambda key: None,
    )
    return SimpleNamespace(redis=redis, key=lambda slug, mark: f"{slug}/{mark}")


def test_a_full_pass_stamps_last_tick_and_the_heartbeat_and_ends_the_early_end_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, ...]] = []
    store = _closing_store(calls)
    assert _run("closing", calls, _pass(store=store, ended=report.FULL), monkeypatch) == []
    assert calls == [
        ("set", "sw/last-tick", 7),
        ("heartbeat", store, "sw", 7, DOC),
        ("delete", "sw/early-end-streak"),
        ("publish", store, "sw", DOC, "view", None, None),
    ]


def test_an_early_ended_pass_stamps_last_tick_and_the_heartbeat_and_keeps_its_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, ...]] = []
    store = _closing_store(calls)
    assert _run("closing", calls, _pass(store=store, ended=report.EARLY), monkeypatch) == []
    assert calls == [
        ("set", "sw/last-tick", 7),
        ("heartbeat", store, "sw", 7, DOC),
        ("publish", store, "sw", DOC, "view", None, None),
    ]


def test_a_pass_that_never_ended_stamps_nothing_and_still_publishes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    store = _closing_store(calls)
    assert _run("closing", calls, _pass(store=store), monkeypatch) == []
    assert calls == [("publish", store, "sw", DOC, "view", None, None)]


def test_the_status_publish_hands_over_the_doc_and_view(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    failure = RuntimeError("tick failed")
    assert _run("closing", calls, _pass(failure=failure), monkeypatch) == []
    assert calls == [("publish", STORE, "sw", DOC, "view", failure, None)]


def test_the_status_publish_hands_over_the_findings_the_health_step_found(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    found = [{"kind": "stale"}]
    assert _run("closing", calls, _pass({"found": found}), monkeypatch) == []
    assert calls == [("publish", STORE, "sw", DOC, "view", None, found)]
