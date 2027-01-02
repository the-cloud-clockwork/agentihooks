"""The start and observation steps of the tick pass: config load, the stopped branch and the observation sweeps."""

# pyright: reportUnusedFunction=false

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial
from importlib import import_module
from inspect import signature
from types import MappingProxyType
from typing import Any

from scripts.swarm import agent_reads, operator_grace, quota_samples
from scripts.swarm.ledger_client import LedgerOffline
from scripts.swarm.store import MASTER, SwarmConfig
from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.engine import SLOW
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, Left, budgets, hold, pass_domains

reports: Any = import_module("scripts.hive.reports")
dead_resume: Any = import_module("scripts.swarm.dead_resume")
failed_panes: Any = import_module("scripts.swarm.failed_panes")
held_elsewhere: Any = import_module("scripts.swarm.held_elsewhere")
idle_state: Any = import_module("scripts.swarm.idle")
launch_check: Any = import_module("scripts.swarm.launch_check")
live_binding: Any = import_module("scripts.swarm.live_binding")
master_retire: Any = import_module("scripts.swarm.master_retire")
master_start: Any = import_module("scripts.swarm.master_start")
readiness: Any = import_module("scripts.swarm.readiness")
reaper: Any = import_module("scripts.swarm.reaper")
retire_watch: Any = import_module("scripts.swarm.retire_watch")
stand_in: Any = import_module("scripts.swarm_v2.stand_in")

RAISED = "raised"
PASS_SETUP = "pass setup"
PASS_KEYS = ("slug", "store", "ledger", "runtime", "now_ms", "box")


def _run(call: Callable[..., Any], _module: Any, get: Callable[[str], Any]) -> Any:
    """Run the tick step function ``call`` with the pass state and the box values it declares, holding the exception
    it raises."""
    box = get("box")
    try:
        values = {key: get(key) for key in PASS_KEYS}
        return call(**{name: values[name] if name in values else box[name] for name in signature(call).parameters})
    except (Left, LedgerOffline):
        return []
    except (Exception, SystemExit) as exc:
        hold(box, exc)
        return []


def raise_held(box: dict[str, Any]) -> None:
    """Raise the exception a step held, as the hand written pass let it escape."""
    if RAISED in box:
        raise box[RAISED]


def step_config_load(slug: str, store: Any, box: dict[str, Any]) -> list[str]:
    box["config"] = store.ensure_code(slug)
    return []


def step_stopped_branch(
    slug: str,
    config: SwarmConfig,
    store: Any,
    ledger: Any,
    runtime: Any,
    now_ms: int,
    box: dict[str, Any],
) -> list[str]:
    automated_gc: Any = import_module("scripts.swarm.automated_gc")

    actions: list[str] = []
    if config.state == "stopped":
        doc = tick.timing.call(tick.pass_state, ledger, slug)
        rows = {t["id"]: t for t in doc["tasks"]}
        actions = automated_gc.run(
            slug, store, ledger, runtime, now_ms, partial(tick._collected, slug, store, ledger, rows)
        )
        retired = store.redis.get(store.key(slug, "master-retired-tasks")) is not None
        if not tick._woken(slug, config, store, ledger) and (not retired or tick.lifetime.sleeping(slug, store, rows)):
            box["finished"] = True
            tick.outage.unshare(store, slug)
            return (
                actions
                + tick.skip_refused(tick._close_space, slug, config, store, runtime)
                + tick._close_inbox(slug, store, doc)
            )
        box["config"] = store.update(slug, state="paused")
        actions.append("the operator wrote on the ledger, paused to start the master")
    return actions


def step_pane_evidence(slug: str, store: Any, runtime: Any, now_ms: int) -> list[str]:
    return tick.skip_refused(tick.pane_evidence.sweep, slug, store, runtime, now_ms)


def step_execution_reconcile(slug: str, store: Any, runtime: Any, now_ms: int) -> list[str]:
    return tick.skip_refused(store.execution_registry.reconcile, slug, runtime, now_ms)


def step_master_move_fail_over(slug: str, config: SwarmConfig, store: Any, runtime: Any, now_ms: int) -> list[str]:
    return tick.skip_refused(tick.master_move.fail_over, slug, config, store, runtime, now_ms)


def step_recover_master(slug: str, config: SwarmConfig, store: Any, runtime: Any, now_ms: int) -> list[str]:
    return tick.skip_refused(tick._recover_master, slug, config, store, runtime, now_ms)


def step_front_door_give_back(slug: str, config: SwarmConfig, store: Any, runtime: Any, now_ms: int) -> list[str]:
    return tick.skip_refused(stand_in.give_back, slug, config, store, runtime, now_ms)


def step_ledger_state(slug: str, store: Any, ledger: Any, box: dict[str, Any]) -> list[str]:
    doc = tick.freeze.watched(slug, store, ledger, tick.timing.call(tick.pass_state, ledger, slug))
    box.update(doc=doc, rows=MappingProxyType({t["id"]: t for t in doc["tasks"]}))
    return []


def step_automated_cleanup(
    slug: str,
    store: Any,
    ledger: Any,
    runtime: Any,
    rows: dict[str, dict[str, Any]],
    now_ms: int,
) -> list[str]:
    automated_gc: Any = import_module("scripts.swarm.automated_gc")

    collect = partial(tick._collected, slug, store, ledger, rows)
    return tick.skip_refused(automated_gc.run, slug, store, ledger, runtime, now_ms, collect)


def step_exits_sweep(slug: str, store: Any, ledger: Any) -> list[str]:
    return tick.skip_dropped(
        tick.exits.sweep,
        tick.InboxStore(store.redis),
        slug,
        store,
        lambda: {t["id"]: t for t in tick.timing.call(tick.pass_state, ledger, slug)["tasks"]},
    )


def step_master_start_watch(
    slug: str, config: SwarmConfig, store: Any, ledger: Any, runtime: Any, now_ms: int
) -> list[str]:
    return tick.skip_refused(tick.master_start.observe, slug, config, store, ledger, runtime, now_ms)


def step_launch_checks(
    slug: str,
    store: Any,
    ledger: Any,
    runtime: Any,
    rows: dict[str, dict[str, Any]],
    doc: dict[str, Any],
    now_ms: int,
) -> list[str]:
    return tick.skip_refused(tick._launch_checks, slug, store, ledger, runtime, rows, doc, now_ms)


def step_track_outages(slug: str, store: Any, runtime: Any, rows: dict[str, dict[str, Any]], now_ms: int) -> list[str]:
    return tick.skip_refused(tick.resume.track_outages, slug, store, runtime, rows, now_ms) or []


def step_verify(
    slug: str,
    store: Any,
    ledger: Any,
    runtime: Any,
    rows: dict[str, dict[str, Any]],
    now_ms: int,
) -> list[str]:
    return tick.skip_refused(tick._verify, slug, store, ledger, runtime, rows, now_ms)


def step_spawn_hold_clear(slug: str, store: Any) -> list[str]:
    store.redis.delete(store.key(slug, tick.SPAWN_HOLD))
    return []


def step_pass_budget(slug: str, store: Any) -> list[str]:
    tick.engine.update_pass_budget(store, slug)
    return []


CONFIGURED = frozenset({"stopped branch"})
LISTED = budgets.OBSERVED
CONFIG = pass_domains("config")
ROWS = pass_domains("rows")


@dataclass
class _Verifying:
    """The pass state one verify run judges its agents with, and the live binding reports it has yet to store."""

    slug: str
    store: Any
    ledger: Any
    runtime: Any
    rows: dict[str, Any]
    now_ms: int
    pending: dict[str, str] = field(default_factory=dict)


def _verify(slug: str, store: Any, ledger: Any, runtime: Any, rows: dict[str, Any], now_ms: int) -> list[str]:
    judging = _Verifying(slug, store, ledger, runtime, rows, now_ms)
    try:
        with agent_reads.one_pass(store, slug):
            actions = _verify_pass(judging)
    except Exception as failure:
        try:
            live_binding.write(store, slug, judging.pending)
        except Exception as write_failure:
            failure.add_note(f"Live binding reports could not be stored: {type(write_failure).__name__}")
        raise
    live_binding.write(store, slug, judging.pending)
    return actions


def _verify_pass(judging: _Verifying) -> list[str]:
    from scripts.hub.reconciler import admitted_agents, legacy_agents

    slug, store, runtime, now_ms = judging.slug, judging.store, judging.runtime, judging.now_ms
    legacy = legacy_agents(store, slug)
    listed = legacy + admitted_agents(store, slug, legacy)
    agent_reads.load(store, slug)
    judged = launch_check.judged(store, slug, listed)
    agents, actions = [a for a in listed if a.name not in judged], list[str]()
    bound = [a for a in listed if a.name not in judged or live_binding.managed(a)]
    facts, live_names = runtime.bindings(bound), runtime.live_names()
    legacy_names = {a.name for a in legacy}
    agents = [a for a in agents if a.name in legacy_names or a.name in facts]
    holders = held_elsewhere.holders(store) if any(agent.lane == MASTER for agent in agents) else dict[str, set[str]]()
    for agent in agents:
        if agent.state == "awaiting-decision" or (agent.lane == MASTER and agent.state == "starting"):
            continue
        if tick._ended(agent, judging.rows):
            continue
        fact = facts.get(agent.name, {})
        if _held(judging, agent, holders, fact) or dead_resume.skip_binding(agent, facts, live_names):
            continue
        agent, followed = tick._follow(slug, store, runtime, agent, fact.get("rebound"))
        actions.extend(followed)
        if agent is None:
            continue
        filled = live_binding.hosted_home(store, live_binding.fill(agent, fact))
        if filled != agent:
            agent = store.execution_registry.observe(slug, agent, filled)
        differences = live_binding.record(
            store, slug, agent, facts.get(agent.name, {"process": False}), now_ms, judging.pending
        )
        if not differences:
            if agent.state == "retiring":
                store.execution_registry.observe(slug, agent, replace(agent, state="working"))
            continue
        with agent_reads.live():
            if _held(judging, agent, holders, fact, mismatched=True):
                del judging.pending[agent.name]
                continue
            live = agent.name in facts and "process" not in differences
            actions.append(_mismatched(judging, agent, differences, live))
    return actions


def _held(
    judging: _Verifying,
    agent: Any,
    holders: dict[str, set[str]],
    fact: dict[str, Any],
    *,
    mismatched: bool = False,
) -> bool:
    slug, store, now_ms = judging.slug, judging.store, judging.now_ms
    uncertain = mismatched or not fact or fact.get("process") is False
    unchanged = replace(agent, state="working") if agent.state == "retiring" else agent
    if not (
        (uncertain and held_elsewhere.beating(slug, store, unchanged, now_ms))
        or held_elsewhere.keep(slug, store, unchanged, holders, now_ms)
        or held_elsewhere.unseen(slug, store, unchanged, fact, now_ms)
    ):
        return False
    with agent_reads.live():
        return (
            (uncertain and held_elsewhere.beating(slug, store, agent, now_ms))
            or held_elsewhere.keep(slug, store, agent, holders, now_ms)
            or held_elsewhere.unseen(slug, store, agent, fact, now_ms)
        )


def _mismatched(judging: _Verifying, agent: Any, differences: dict[str, Any], live: bool) -> str:
    """Keep, hold or retire an agent that differs from its assignment and answer the action."""
    slug, store, ledger, runtime = judging.slug, judging.store, judging.ledger, judging.runtime
    rows, now_ms = judging.rows, judging.now_ms
    fields = ", ".join(differences)
    saved = live_binding.relaunch_assignment(agent, rows.get(agent.task, {}), store.config(slug))
    if agent.lane == MASTER and "process" not in differences and not live_binding.complete(saved):
        return f"kept {agent.name} after mismatched {fields}: its relaunch assignment is incomplete"
    if held := master_retire.hold(store, slug, agent, f"mismatched {fields}", live, now_ms):
        store.redis.hset(store.key(slug, "launch-assignments"), agent.task, json.dumps(saved))
        return held
    gone = retire_watch.reported_gone(store, agent, now_ms)
    if not gone and not tick._retire_or_stop(slug, runtime, agent, "mismatch", store):
        store.put_agent(slug, replace(agent, state="retiring"))
        return f"could not retire {agent.name} after mismatched {fields}, retrying next tick"
    store.redis.hset(store.key(slug, "launch-assignments"), agent.task, json.dumps(saved))
    dropped = tick._stop_hive(slug, store, agent, "mismatch", tick._drop(slug, store, ledger, rows, agent, refund=True))
    return f"retired {agent.name} after mismatched {fields}" + dropped


def _launch_checks(
    slug: str, store: Any, ledger: Any, runtime: Any, rows: dict[str, Any], doc: dict[str, Any], now_ms: int
) -> list[str]:
    pending, actions = launch_check.pending(store, slug), list[str]()
    waiting = {name: entry for name, entry in pending.items() if entry.get("owner") != launch_check.HUB}
    if not waiting:
        return actions
    agents = [a for a in store.agents(slug) if a.name in waiting]
    for name in set(waiting) - {a.name for a in agents}:
        launch_check.forget(store, slug, name)
    confirmed = [launch_check.canary(store, slug, agent) for agent in agents]
    agents, canaries = [agent for agent, _ in confirmed], {agent.name: miss for agent, miss in confirmed}
    facts = runtime.bindings(agents)
    if any(launch_check.joined_at(agent, doc) is None for agent in agents):
        doc = tick.pass_state(ledger, slug)
    for agent in agents:
        found = launch_check.misses(
            store,
            slug,
            agent,
            facts.get(agent.name, {}),
            doc,
            launch_check.bundled(agent.profile),
            launch_check.expected(agent),
        )
        found.update(canaries[agent.name])
        if found and not launch_check.due(agent, found, now_ms):
            continue
        if found:
            miss = launch_check.Miss(agent, found, waiting[agent.name]["relaunch"])
            actions.append(tick._failed_launch(slug, store, ledger, runtime, rows, miss, now_ms))
            continue
        elapsed = (launch_check.joined_at(agent, doc) or now_ms) - launch_check.session_started_at(agent)
        launch_check.record(store, slug, agent, found, now_ms, elapsed)
        launch_check.forget(store, slug, agent.name)
        launch_check.clear_relaunched(store, slug, agent.task)
        tick._settle_admission(slug, runtime, agent)
        actions.append(f"{agent.name} passed its launch check in {elapsed // 1000} seconds")
    return actions


def _failed_hive_launch(
    slug: str, store: Any, ledger: Any, runtime: Any, rows: dict[str, Any], miss: Any, now_ms: int
) -> str:
    agent, found = miss.agent, miss.found
    if not tick._retire_launch(slug, store, runtime, agent, now_ms):
        return f"could not retire {agent.name} after its hive join failed, retrying next tick"
    launch_check.record(store, slug, agent, found, now_ms, now_ms - launch_check.session_started_at(agent))
    launch_check.forget(store, slug, agent.name)
    if agent.lane == MASTER:
        ledger.notify(slug, launch_check.told(found, "retired"))
    return f"retired {agent.name} after its hive join failed" + tick._drop(slug, store, ledger, rows, agent)


def _failed_launch(
    slug: str, store: Any, ledger: Any, runtime: Any, rows: dict[str, Any], miss: Any, now_ms: int
) -> str:
    agent, found = miss.agent, miss.found
    fields, elapsed = ", ".join(found), now_ms - launch_check.session_started_at(agent)
    if idle_state.working(store.redis, slug, agent.name, now_ms):
        launch_check.record(store, slug, agent, found, now_ms, elapsed, held=True)
        launch_check.forget(store, slug, agent.name)
        return f"{agent.name} failed its launch check on {fields}; reported only while working"
    hive = bool(agent.hive or reports.host(agent))
    if (
        hive
        and not set(found) <= launch_check.REPORT_ONLY
        and (not miss.relaunch or launch_check.relaunched(store, slug, agent.task))
    ):
        return tick._failed_hive_launch(slug, store, ledger, runtime, rows, miss, now_ms)
    if hive and set(found) <= launch_check.REPORT_ONLY:
        tick._settle_admission(slug, runtime, agent)
    if not miss.relaunch or set(found) <= launch_check.REPORT_ONLY:
        outcome, said = "report", f"{agent.name} failed its launch check on {fields}; reported only"
    elif launch_check.relaunched(store, slug, agent.task):
        outcome, said = "spent", f"{agent.name} failed its launch check on {fields}; its one relaunch is spent"
    elif held := master_retire.hold(
        store, slug, agent, f"its launch check failed on {fields}", agent.name in runtime.live_names(), now_ms
    ):
        return held
    elif not tick._retire_launch(slug, store, runtime, agent, now_ms):
        return f"could not retire {agent.name} after its launch check failed on {fields}, retrying next tick"
    else:
        outcome = "relaunch"
    launch_check.record(store, slug, agent, found, now_ms, elapsed, held=outcome == "spent")
    launch_check.forget(store, slug, agent.name)
    enforced = {field: values for field, values in found.items() if field not in launch_check.REPORT_ONLY}
    if agent.lane == MASTER and enforced:
        ledger.notify(slug, launch_check.told(enforced, outcome))
    if outcome != "relaunch":
        return said  # pyright: ignore[reportPossiblyUnboundVariable]
    launch_check.mark_relaunched(store, slug, agent.task)
    saved = live_binding.relaunch_assignment(agent, rows.get(agent.task, {}), store.config(slug))
    store.redis.hset(store.key(slug, "launch-assignments"), agent.task, json.dumps(saved))
    pending = master_start.read(store, slug)
    if agent.lane == MASTER and pending.get("name") == agent.name:
        master_start.save(store, slug, {**pending, "name": "", "retry": True, "at": now_ms})
    return f"retired {agent.name} after its launch check failed on {fields}" + tick._drop(
        slug, store, ledger, rows, agent
    )


def _retire_launch(slug: str, store: Any, runtime: Any, agent: Any, now_ms: int) -> bool:
    if agent.lane == MASTER and operator_grace.staying(store, slug, [agent], runtime.live_names(), now_ms):
        return False
    local = agent.runtime_backend == "local" and not reports.host(agent)
    exited = local and agent.lane != MASTER and agent.name not in runtime.live_names()
    kept = replace(agent, pane_id="") if exited else agent
    gone = retire_watch.reported_gone(store, agent, now_ms)
    if not gone and not runtime.retire(kept, homes=reaper.scratch_homes(slug, agent.task)):
        return False
    if exited:
        failed_panes.hold(store, slug, agent, now_ms, tick.EXITED_BEFORE_LIFE)
    return True


STEPS = (
    CallStep(
        "config load",
        "start",
        partial(_run, step_config_load),
        frozenset({"command runner", "reboot pass"}),
        writes=CONFIG,
    ),
    CallStep(
        "stopped branch",
        "start",
        partial(_run, step_stopped_branch),
        frozenset({"config load"}),
        CONFIG,
        pass_domains("finished", "config"),
    ),
    CallStep("spawn hold clear", PASS_SETUP, partial(_run, step_spawn_hold_clear)),
    CallStep("pass budget", PASS_SETUP, partial(_run, step_pass_budget)),
    CallStep("pane evidence", "observe", partial(_run, step_pane_evidence), lane=SLOW),
    CallStep("execution reconcile", "observe", partial(_run, step_execution_reconcile)),
    CallStep("master move fail over", "observe", partial(_run, step_master_move_fail_over), CONFIGURED, CONFIG),
    CallStep("recover master", "observe", partial(_run, step_recover_master), CONFIGURED, CONFIG),
    CallStep("ledger state", "observe", partial(_run, step_ledger_state), writes=pass_domains("doc", "rows")),
    CallStep("automated cleanup", "observe", partial(_run, step_automated_cleanup), frozenset({"ledger state"}), ROWS),
    CallStep("exits sweep", "observe", partial(_run, step_exits_sweep), feature="exits-sweep-batch-home"),
    CallStep("master start watch", "observe", partial(_run, step_master_start_watch), CONFIGURED, CONFIG),
    CallStep("launch checks", "observe", partial(_run, step_launch_checks), LISTED, pass_domains("rows", "doc")),
    CallStep("track outages", "observe", partial(_run, step_track_outages), LISTED, ROWS),
    CallStep("verify", "observe", partial(_run, step_verify), LISTED, ROWS, feature="swarm-tick-observe-verify"),
)

list(map(registry.register, STEPS))

tick: Any = import_module("scripts.swarm.tick")


def _lab_capacity(tick: Any, get: Callable[[str], Any]) -> list[str]:
    """Read the CI lab capacity of the swarm's configured lab into its lab block and ship its rows to the metrics
    outbox; a swarm without a lab address reads nothing."""
    lab_capacity: Any = import_module("scripts.swarm.lab_capacity")
    metrics: Any = import_module("scripts.swarm.metrics")
    slug, store, now_ms = get("slug"), get("store"), get("now_ms")
    found = lab_capacity.capture(store, slug, store.config(slug).lab_url, now_ms)
    return metrics.record(lab_capacity.TABLE, found, now_ms) if found else []


registry.register(
    CallStep(
        "lab capacity",
        "observe",
        _lab_capacity,
        needs=frozenset(),
        reads=frozenset(),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"metrics"}),
        feature="lab-capacity-reader",
    )
)


def _quota_pace_sample(tick: Any, get: Callable[[str], Any]) -> list[str]:
    """Append each subscription account's newest weekly quota reading from the stored decision to its sample list,
    clearing the list once its weekly reset passed."""
    tools: Tools | None = get("tools")
    if tools is None:
        return []
    deadline: Deadline = get("deadline")
    port = tools.coordination
    raw = port.store_read("redis.get", (quota_samples.decision_key(get("slug")),), {}, deadline=deadline)
    rows: list[dict[str, Any]] = json.loads(raw).get("accounts", []) if raw else []
    now = quota_samples.now_s()
    for row in filter(quota_samples.subscription, rows):
        key = quota_samples.key(row["harness"], row["name"])
        port.store_write("append_quota_sample", (key, quota_samples.sample(row), now), {}, deadline=deadline)
    return []


registry.register(
    CallStep(
        "quota pace sample",
        "observe",
        _quota_pace_sample,
        needs=frozenset(),
        reads=frozenset(),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"coordination"}),
        feature="quota-pace-samples",
    )
)

registry.register(
    CallStep(
        "front door give back",
        "observe",
        partial(_run, step_front_door_give_back),
        needs=CONFIGURED | {"recover master"},
        reads=CONFIG,
        writes=frozenset(),
        lane=Lane("tick"),
        effects=frozenset({"coordination", "inbox"}),
        feature="front-door-give-back",
    )
)
