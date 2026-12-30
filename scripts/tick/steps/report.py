"""The report steps of the tick wrapper: ledger events, watches, findings, metrics, wake, snapshot, heartbeat and status."""

import os
from collections.abc import Callable
from functools import partial
from typing import Any

from scripts.gates import intent, progress, quiet
from scripts.gates.verdicts import Verdicts
from scripts.swarm import (
    bottleneck_status,
    commands,
    dispatcher,
    doc_items,
    doc_report,
    done_gate,
    ledger_events,
    long_wait,
    metrics,
    metrics_process,
    overrun,
    ready,
    reaper,
    restart_check,
    stall_watch,
    tick_heartbeat,
    timing,
    waits,
)
from scripts.swarm.health import early_ends, step_starvation
from scripts.tick import cpu_worker, registry
from scripts.tick.adapters.calls import SpawnStoreCalls
from scripts.tick.deadline import Deadline
from scripts.tick.engine import SLOW, cadence_s, interval_s
from scripts.tick.pool import CLOSING_LANE
from scripts.tick.step import Lane
from scripts.tick.steps import DEADLINE, CallStep, DeclaredBox, actions_of, hook_domains, pass_domains
from scripts.tick.steps.host import held, listed, viewed

Get = Callable[[str], Any]


def _reread(get: Get) -> Callable[[str], Any]:
    return ledger_events.fresh_reader(get("view"), cache=get("store").redis)


def _event_pass(cli: Any, get: Get) -> Any:
    return cli.skip_refused(
        ledger_events.event_pass,  # pyright: ignore[reportUnknownMemberType]
        get("inbox"),
        get("store"),
        get("slug"),
        get("doc"),
        get("ledger"),
        cli.now_ms(),
        get("view"),
    )


def _done_recheck(cli: Any, get: Get) -> Any:
    return cli.skip_refused(
        done_gate.recheck_pass,  # pyright: ignore[reportUnknownMemberType]
        get("store"),
        get("slug"),
        get("doc"),
        get("ledger"),
        cli.now_ms(),
        get("view"),
    )


def _progress_checks(cli: Any, get: Get) -> Any:
    return cli.skip_refused(
        progress.checks_pass,  # pyright: ignore[reportUnknownMemberType]
        get("store").redis,
        get("slug"),
        get("doc")["tasks"],
        get("view"),
        cli.now_ms(),
    )


def _waits_end(cli: Any, get: Get) -> Any:
    return cli.skip_refused(
        waits.end_pass,  # pyright: ignore[reportUnknownMemberType]
        get("store"),
        get("slug"),
        get("rows"),
        get("inbox"),
        get("view"),
        cli.now_ms(),
        _reread(get),
    )


def _merge_pass(cli: Any, get: Get) -> Any:
    room = ready.Room(get("config").merge_groups)  # pyright: ignore[reportUnknownMemberType]
    return cli.skip_refused(
        ready.merge_pass,  # pyright: ignore[reportUnknownMemberType]
        ready.Pass(get("store"), get("slug"), get("ledger"), get("view"), _reread(get), cli.now_ms(), room=room),  # pyright: ignore[reportUnknownMemberType]
        get("rows"),
        get(DEADLINE),
    )


def _stall_watch(cli: Any, get: Get) -> Any:
    store, slug, ledger, runtime = get("store"), get("slug"), get("ledger"), get("runtime")
    live = get("box")["live"]
    return cli.skip_refused(
        stall_watch.stall_pass,  # pyright: ignore[reportUnknownMemberType]
        stall_watch.Watch(
            store,
            slug,
            ledger,
            get("view"),
            frozenset(live),
            lambda agent: runtime.retire(agent, homes=reaper.scratch_homes(slug, agent.task)),  # pyright: ignore[reportUnknownArgumentType, reportUnknownLambdaType, reportUnknownMemberType]
            stall_watch.ready_lanes(slug, store, ledger, get("doc"), cli.now_ms()),
            cli.now_ms(),
            reread=_reread(get),
        ),
        get("doc"),
    )


def _overrun(cli: Any, get: Get) -> Any:
    slug, runtime = get("slug"), get("runtime")
    return cli.skip_refused(
        overrun.overrun_pass,  # pyright: ignore[reportUnknownMemberType]
        overrun.Watch(
            get("store"),
            slug,
            get("ledger"),
            frozenset(get("box")["live"]),
            lambda agent: runtime.retire(agent, homes=reaper.scratch_homes(slug, agent.task)),  # pyright: ignore[reportUnknownArgumentType, reportUnknownLambdaType, reportUnknownMemberType]
            cli.now_ms(),
        ),
        get("doc"),
    )


def _quiet(cli: Any, get: Get) -> Any:
    return cli.skip_refused(quiet.quiet_pass, get("store"), get("slug"), get("rows"), cli.now_ms())  # pyright: ignore[reportUnknownMemberType]


def _doc_report(cli: Any, get: Get) -> Any:
    return cli.skip_refused(
        doc_report.report_pass,  # pyright: ignore[reportUnknownMemberType]
        get("inbox"),
        get("ledger"),
        get("slug"),
        get("doc")["tasks"],
        cli.now_ms(),
        get("config").watchdog_address,
    )


def _priorities(cli: Any, get: Get) -> Any:
    return cli.skip_refused(
        dispatcher.priorities,  # pyright: ignore[reportUnknownMemberType]
        get("store"),
        get("slug"),
        get("doc"),
        get("ledger"),
        get("view"),
        cli.now_ms(),
    )


def _health_current(get: Get, deadline: Deadline, doc: Any, view: Any, record: Any, box: Any) -> bool:
    current_box = get("box")
    captured = box.box if isinstance(box, DeclaredBox) else box
    current = current_box.box if isinstance(current_box, DeclaredBox) else current_box
    return (
        not deadline.expired
        and current is captured
        and get("doc") is doc
        and get("view") is view
        and timing.PASS.get() is record
        and (record is None or "end_ms" not in record)
    )


def _health_findings(cli: Any, get: Get) -> None:
    doc, view, box = get("doc"), get("view"), get("box")
    box["health attempted"] = True
    try:
        deadline, current = get(DEADLINE), timing.PASS.get()
        if not _health_current(get, deadline, doc, view, current, box):
            return
        tools = get("tools")
        store = SpawnStoreCalls(tools.coordination, deadline, tools.inbox)
        gathered = tools.host.run(
            {
                "job": "health gather",
                "store": store,
                "config": get("config"),
                "tasks": doc.get("tasks", []),
                "events": doc.get("_meta", {}).get("events", []),
                "stamps": doc.get("_meta", {}).get("stamps", {}),
                "view": view,
            },
            deadline=deadline,
        )
        if not _health_current(get, deadline, doc, view, current, box):
            return
        with timing.step("health worker") as sample:
            reply = cpu_worker.WORKER.run(cpu_worker.HEALTH, gathered.snapshot, deadline)
            if sample is not None:
                sample.update(worker_pid=reply.pid, worker_cpu_s=reply.cpu_s)
        if not _health_current(get, deadline, doc, view, current, box):
            return
        found = tools.host.run(
            {"job": "health apply", "store": store, "gathered": gathered, "found": reply.value}, deadline=deadline
        )
        if _health_current(get, deadline, doc, view, current, box):
            box["found"] = found
    except Exception as failure:
        box["health failure"] = failure
        raise


def _findings_pass(cli: Any, get: Get) -> Any:
    return cli.skip_refused(
        ledger_events.findings_pass,  # pyright: ignore[reportUnknownMemberType]
        get("inbox"),
        get("store"),
        get("slug"),
        get("box")["found"],
        get("doc"),
    )


def _metrics(cli: Any, get: Get) -> list[str]:
    box, view = get("box"), get("view")
    findings = box.get("found")
    unavailable: list[str] = []
    if findings is None:
        unavailable.append("metrics health findings unavailable: health findings step stored no result")
    if view is None:
        unavailable.append("metrics pull request view unavailable: pull request samples omitted")
    recorded = timing.call(  # pyright: ignore[reportUnknownMemberType]
        metrics.record_pass,
        get("slug"),
        cli.now_ms(),
        get("count"),
        os.environ,
        metrics.metrics_swarm.TickInput(
            get("store"),
            get("doc"),
            [] if findings is None else findings,
            view,
            get("ledger"),
            partial(metrics_process.report, deadline=get(DEADLINE)),
        ),
    )
    return [*unavailable, *recorded]


def _bottleneck_status(cli: Any, get: Get) -> Any:
    return cli.skip_refused(bottleneck_status.refresh, get("slug"), get("store"), cli.now_ms())


def _inbox_wake(cli: Any, get: Get) -> Any:
    window = cli.wake.window_ms(os.environ)  # pyright: ignore[reportUnknownMemberType]
    return cli.skip_refused(cli.wake.maintenance, get("inbox"), get("slug"), get("agents"), cli.now_ms(), window)  # pyright: ignore[reportUnknownMemberType]


def _snapshot_job(cli: Any, get: Get) -> list[str]:
    started = timing.call(cli.snapshot_job.start, get("store"), get("slug"), cli.now_ms(), os.environ)  # pyright: ignore[reportUnknownMemberType]
    return ["started automatic snapshot"] if started else []


def _last_tick(cli: Any, get: Get) -> None:
    if get("ended") is None:
        return
    store = get("store")
    store.redis.set(store.key(get("slug"), "last-tick"), cli.now_ms())


def _heartbeat(cli: Any, get: Get) -> None:
    ended = get("ended")
    if ended is None:
        return
    tick_heartbeat.write(get("store"), get("slug"), cli.now_ms(), get("doc"))  # pyright: ignore[reportUnknownMemberType]
    if ended == FULL:
        early_ends.clear(get("store"), get("slug"))


def early_end(store: Any, slug: str, missing: KeyError, left: list[str]) -> list[str]:
    """Count a pass that ended early because no step stored ``missing`` and return the line naming that value and the
    ``left`` steps of the pass; the closing group stamps its last tick and heartbeat."""
    early_ends.note(store, slug, missing.args[0])
    steps = ", ".join(dict.fromkeys(left)) or "no recorded step"
    return [f"pass ended early: no step stored {missing.args[0]}, the pass left {steps}"]


def _status_publish(cli: Any, get: Get) -> None:
    box = get("box")
    found, failure = box.get("found"), get("failure")
    rejected = (
        box.get("health attempted") and (failure is None or failure is box.get("health failure"))
    ) or isinstance(failure, cpu_worker.WorkerError)
    if found is None and (failure is None or rejected):
        found = commands.published_findings(get("store"), get("slug"))
    if found is None and rejected:
        found = []
    cli._publish_tick_status(get("store"), get("slug"), get("doc"), get("view"), failure, found)


CLOSING_GROUP = "closing"
CLOSING = Lane(CLOSING_LANE)
FULL = "full"
EARLY = "early"
VIEWED = frozenset({"tick view"})
FOUND = frozenset({"health findings"})
VIEW = pass_domains("view")
DOC = hook_domains("doc")
ROWS = hook_domains("rows")
CONFIGURED = hook_domains("config", "doc")

STEPS = (
    CallStep(
        "ledger event pass",
        "wrapper events",
        held(viewed("ledger event pass", _event_pass)),
        VIEWED,
        VIEW | DOC,
        lane=SLOW,
    ),
    CallStep(
        "done recheck", "wrapper events", held(viewed("done recheck", _done_recheck)), VIEWED, VIEW | DOC, lane=SLOW
    ),
    CallStep(
        "progress checks",
        "wrapper events",
        held(viewed("progress checks", _progress_checks)),
        VIEWED,
        VIEW | DOC,
        lane=SLOW,
    ),
    CallStep(
        "waits end",
        "wrapper events",
        held(viewed("waits end", _waits_end)),
        VIEWED,
        VIEW | ROWS,
        lane=CallStep.lane,
        kept=True,
    ),
    CallStep(
        "merge pass",
        "wrapper events",
        held(viewed("merge pass", _merge_pass)),
        VIEWED,
        VIEW | ROWS | hook_domains("config"),
        lane=CallStep.lane,
        kept=True,
    ),
    CallStep(
        "stall watch",
        "wrapper events",
        held(viewed("stall watch", _stall_watch)),
        VIEWED | {"live agents"},
        pass_domains("live", "view") | CONFIGURED,
        frozenset(),
    ),
    CallStep("overrun pass", "wrapper events", held(_overrun), frozenset({"live agents"}), pass_domains("live") | DOC),
    CallStep("quiet pass", "wrapper events", held(_quiet), reads=ROWS),
    CallStep("doc report", "wrapper events", held(_doc_report), reads=CONFIGURED, lane=SLOW),
    CallStep(
        "priorities sweep",
        "wrapper events",
        held(viewed("priorities sweep", _priorities)),
        VIEWED,
        VIEW | DOC,
        lane=SLOW,
    ),
    CallStep(
        "health findings",
        "wrapper events",
        held(_health_findings),
        VIEWED,
        VIEW | CONFIGURED,
        pass_domains("found", "health attempted", "health failure"),
        lane=SLOW,
        effects=frozenset({"coordination", "host"}),
        feature="tick-health-findings-worker",
    ),
    CallStep("findings pass", "wrapper events", held(_findings_pass), FOUND, pass_domains("found") | DOC, lane=SLOW),
    CallStep(
        "metrics record",
        "wrapper metrics",
        held(_metrics),
        FOUND,
        pass_domains("found", "view") | hook_domains("doc", "count"),
        lane=SLOW,
        feature="metrics-report-process",
        optional_needs=FOUND,
        kept=True,
    ),
    CallStep("bottleneck status", "wrapper metrics", held(_bottleneck_status), lane=SLOW),
    CallStep(
        "inbox wake", "wrapper metrics", held(_inbox_wake), frozenset({"page relay"}), pass_domains("agents"), lane=SLOW
    ),
    CallStep("snapshot job", "wrapper metrics", held(_snapshot_job), writes=frozenset()),
    CallStep("last tick", CLOSING_GROUP, held(_last_tick), lane=CLOSING),
    CallStep("heartbeat", CLOSING_GROUP, held(_heartbeat), reads=DOC, lane=CLOSING),
    CallStep(
        "status publish",
        CLOSING_GROUP,
        held(_status_publish),
        FOUND,
        pass_domains("found", "view", "health attempted", "health failure") | DOC,
        lane=CLOSING,
        kept=True,
        feature="tick-status-publish-last-findings",
    ),
)

for _step in STEPS:
    registry.register(_step)


def _doc_items_map(tick: Any, get: Callable[[str], Any]) -> list[str]:
    """Map the newest watchdog document copy on the ledger onto its tasks once each time the copy changes."""
    return doc_items.map_changed(get("doc"), get("tools"), get("deadline"))


registry.register(
    CallStep(
        "doc items map",
        "wrapper events",
        _doc_items_map,
        needs=frozenset({"ledger state", "drained resume"}) | VIEWED,
        reads=pass_domains("doc"),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"coordination", "ledger"}),
        feature="tick-doc-items-map",
    )
)


def _step_starvation(cli: Any, get: Get) -> list[str]:
    """Record each step's last completed run with its window and alarm the master for each starved step.

    Every step's window floors to the configured cadence, critical and wide lanes included, not only the slow lane
    `interval_s` stretches: a cadence raised above a step's declared interval must raise its starvation alarm too,
    so three windows at the production cadence always clears the golden pass duration (`engine.GOLDEN_PASS_S`).
    A step that writes only its own actions does its work inside its run, so its cut run completes when it ends; any
    other step writes for the pass, which goes on without it when it is cut.
    """
    cadence, steps = cadence_s(), registry.steps()
    windows = {step.name: max(interval_s(step, cadence), cadence) for step in steps}
    inside = frozenset(step.name for step in steps if step.writes <= {actions_of(step.name)})
    return step_starvation.step(get("store"), get("slug"), cli.now_ms(), windows, inside)


registry.register(
    CallStep(
        "step starvation",
        CLOSING_GROUP,
        held(_step_starvation),
        needs=frozenset(),
        reads=frozenset(),
        writes=frozenset(),
        lane=CLOSING,
        effects=frozenset({"inbox"}),
        feature="tick-step-starvation",
    )
)


def _progress_heads(tick: Any, get: Get) -> Any:
    """Return the outcomes the progress heads step recorded from the head GitHub shows for each held task."""
    return tick.skip_refused(
        progress.heads_pass,  # pyright: ignore[reportUnknownMemberType]
        get("store").redis,
        get("slug"),
        get("doc")["tasks"],
        get("view"),
        tick.now_ms(),
        progress.origin(get("config").repo),
    )


registry.register(
    CallStep(
        "progress heads",
        "wrapper events",
        held(viewed("progress heads", _progress_heads)),
        needs=VIEWED,
        reads=VIEW | CONFIGURED,
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"source_control"}),
        feature="tick-progress-heads",
    )
)


def _long_waits(cli: Any, get: Get) -> list[str]:
    """Return what the pass logged, handed over or closed of the waits that cannot end soon."""
    slug, agents = get("slug"), get("agents")
    if agents is None:
        agents = listed(get("store"), slug)
    reads = waits.Reads(get("rows"), get("inbox"), get("view"), _reread(get), Verdicts(slug, intent.NAME))
    gates = get("config").gates
    work = long_wait.Pass(get("store"), slug, get("ledger"), reads, cli.now_ms(), agents, gates)
    found: list[str] = cli.skip_refused(long_wait.run, work)
    return found


registry.register(
    CallStep(
        "long waits",
        "wrapper events",
        held(viewed("long waits", _long_waits)),
        needs=VIEWED | {"page relay"},
        reads=VIEW | ROWS | hook_domains("config") | pass_domains("agents"),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"inbox", "ledger"}),
        feature="tick-long-waits",
    )
)


def _restart_check(cli: Any, get: Get) -> list[str]:
    """Return what the pass read of the last restart of the front door's home machine."""
    found: list[str] = cli.skip_refused(
        restart_check.run, get("slug"), get("config"), get("store"), get("ledger"), cli.now_ms()
    )
    return found


registry.register(
    CallStep(
        "restart check",
        "wrapper events",
        held(_restart_check),
        needs=frozenset(),
        reads=CONFIGURED,
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"ledger"}),
        feature="workstation-restart-check",
    )
)
