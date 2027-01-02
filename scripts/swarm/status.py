"""The swarm status report the ledger page reads, built from the swarm store and a ledger state already in hand."""

import json
import os
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from itertools import islice
from typing import Any

from hooks.config import DEFAULT_COMPACT_LIMIT
from scripts.gates import catalog, lift, modes, progress
from scripts.gates import log as gate_log
from scripts.gates import quiet as quiet_gate
from scripts.gates.talk import WORKER_LANES
from scripts.handoff import transfers
from scripts.hive import (
    admission,
    fold,
    hive_names,
    hive_state,
    master_google_findings,
    master_hive_findings,
    placement_waits,
    registry,
    reports,
    scope,
)
from scripts.inbox import outbox
from scripts.inbox.store import InboxStore
from scripts.swarm import (
    affinity,
    bottleneck,
    bottleneck_status,
    capabilities,
    drain_watch,
    failed_panes,
    hash_pages,
    idle,
    lab_capacity,
    lane_settings,
    launch_check,
    ledger_probe,
    lifecycle,
    live_binding,
    master_critical,
    operator_grace,
    outage,
    overlays,
    plan_cap_floor,
    quota_view,
    readiness,
    remote_control,
    retire_watch,
    review_rounds,
    snapshot,
    stale_nudge,
    stall_watch,
    swarm_lanes,
    swarm_priority,
    tick_master,
    timing,
)
from scripts.swarm.agent_reads import LISTINGS, one_listing
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.health import (
    activity,
    checks,
    counted_leftovers,
    early_ends,
    focus_unclaimed,
    fresh_wait,
    harness_pin,
    hive_writes,
    lab_build,
    merge_stall,
    missing_ledger,
    missing_pods,
    night_watch,
    order_waiting,
    ordering_dependencies,
    pane_watch,
    prompt_backlog,
    quiet_hives,
    restore_wait,
    slow_links,
    spawn_stall,
    standing,
    step_starvation,
    urgent_hold,
    verdicts,
)
from scripts.swarm.health import compute as health_compute
from scripts.swarm.health import findings as health
from scripts.swarm.naming import swarm_name
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import ASSIST, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm.tick import LANES, STARTUP_GRACE_MS, Runtime, agent_status
from scripts.swarm_ledger import plan_shape
from scripts.swarm_v2 import front_door, telemetry
from scripts.swarm_v2.reconciliation import accounts as account_reconciliation
from scripts.swarm_v2.runtime import observe

MIN_COMPACT_LIMIT = 100
UNCLASSIFIED = "unclassified"
PAUSED_WHILE_SLOW = ("idle with claim", "stale claim")
HISTORY_SHOWN = 100


from scripts.swarm_v2.checkpoints import cards as recovery_cards


def now_ms():
    return int(time.time() * 1000)


def task_counts(tasks):
    tasks = [t for t in tasks if not t.get("out_of_scope")]
    return {s: sum(1 for t in tasks if t.get("state") == s) for s in ("open", "claimed", "blocked", "pr", "done")}


@contextmanager
def one_run() -> Iterator[None]:
    """One run of the status command: the hive members, each swarm's agents, launches and launch check reports and the
    live masters are read once, links of masters members the login may not read are asked for once, and the findings
    read beside each other."""
    from scripts.hive import scope
    from scripts.routing import master_account

    with scope.one_pass(), one_listing(), master_account.one_reading(), fold.one_refusal():
        yield


def at_once(*reads: Callable[[], Any]) -> list[Any]:
    """Each read's answer in the order given, with every read running at the same time."""
    with ThreadPoolExecutor(len(reads)) as pool:
        return [answer.result() for answer in [pool.submit(copy_context().run, read) for read in reads]]


def with_view(store: Any, slug: str, read: Callable[[str], dict[str, Any]]) -> tuple[dict[str, Any], Any]:
    """The ledger of ``slug`` as ``read`` gives it and the view of the pull requests it names."""
    from scripts.swarm import ledger_events

    doc = read(slug)
    return doc, ledger_events.tick_view(InboxStore(store.redis), store, slug, doc)


def section_lines(name: str, read: Callable[[], list[str]]) -> list[str]:
    """A status section's lines, or one line naming the section when the Redis role may not read its keys."""
    from scripts.storage.errors import NotPermitted

    try:
        return read()
    except NotPermitted as exc:
        return [f"{name} unreadable: {exc}"]


def readable_hives(store: Any) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The live hives whose pending admission count the Redis role may read, and each live hive it may not read with
    the refusal, so a hive member lists the admission rooms it can read and names the counts it cannot."""
    from scripts.hive.launch import live_hives, pending_reader

    refused: dict[str, str] = {}
    live = live_hives(store, pending_reader(refused))
    unreadable = {hive["id"]: refused[hive["id"]] for hive in live if hive["id"] in refused}
    return [hive for hive in live if hive["id"] not in unreadable], unreadable


def shown_hives(store: Any) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The readable live hives as lines show them: one entry per hive with its own room, its masters member's only
    while the hive itself is not live. A masters member takes no worker, so its room is never added."""
    hives, refused = readable_hives(store)
    inside = fold.owners(store.redis, [{"id": hive_id} for hive_id in hive_state.index(store.redis)])
    shown = {hive["id"]: hive for hive in hives if hive["id"] not in inside}
    for part in hives:
        own = inside.get(part["id"])
        if own is not None and own not in shown and own not in refused:
            record: Any = registry.show(store.redis, own) or {}
            shown[own] = {**part, "id": own, "name": record.get("name", own)}
    unread = {inside.get(hive_id, hive_id): why for hive_id, why in refused.items()}
    return list(shown.values()), {hive_id: why for hive_id, why in unread.items() if hive_id not in shown}


def auto_snapshot(config):
    return {
        "last": snapshot.last_auto(config.slug),
        "kept": len(snapshot.automatic(config.slug)),
        "every_minutes": snapshot.interval_minutes(config, os.environ),
    }


def verdict_store(store, slug):
    return verdicts.VerdictStore(store.redis, store.key(slug, "findings"))


@dataclass(frozen=True)
class Gathered:
    snapshot: health_compute.Snapshot
    agents: list[AgentRecord]


def quiet_claims(
    store: Any, slug: str, agents: list[AgentRecord], tasks: list[dict[str, Any]], at: int
) -> dict[str, int]:
    """The quiet minutes of each worker holding a claim. A hive member finds no progress mark of an agent elsewhere, so
    it leaves that agent out instead of measuring it from its launch."""
    here = scope.found_here(store.redis, slug, agents)
    return quiet_gate.quiet_minutes(store.redis, slug, here, {task["id"]: task for task in tasks}, at)


def ordered_placement_findings(store: Any, slug: str) -> list[health.Finding]:
    placed = swarm_priority.SHOWN.get() or swarm_priority.placement_status(store, slug, now_ms())
    return [
        health.Finding(
            "ordered task has no machine",
            row["task"],
            f"{row['title']}: {row['reason']}",
            ("the saved placement answer",),
            "no live machine allows the ordered task",
            1,
            evidence_identity=(row["task"], row["reason"]),
        )
        for row in placed["tasks"]
    ]


def gather_findings(
    store: Any,
    slug: str,
    config: Any,
    tasks: list[dict[str, Any]],
    events: list[Any],
    view: Any = None,
    stamps: dict[str, dict[str, Any]] | None = None,
) -> Gathered:
    agents, limits = store.agents(slug), health.limits()
    if view is None:
        pending = checks.cached(store.redis, store.key(slug, "checks"), approval=config.autonomy == ASSIST)
        passing = checks.cached_green(store.redis, store.key(slug, "checks"))
    else:
        pending, passing = checks.from_view(view, approval=config.autonomy == ASSIST)
    placement_waits.prune(store, slug, tasks, now_ms())
    events = [
        *events,
        *(
            {
                "kind": "task started" if row["state"] == "started" else "launch failed",
                "target": f"tasks/{row['task']}",
                "error": row["error"],
                "at": row["at"],
                "after": row.get("after"),
                "head": row.get("head"),
            }
            for row in store.launches(slug)
            if row["state"] in ("started", "failed")
        ),
    ]
    quiet = timing.call(quiet_claims, store, slug, agents, tasks, now_ms())
    rows = timing.call(_health_rows, store, slug, agents, quiet, now_ms())
    ledger = {
        "tasks": tasks,
        "_meta": {"events": events},
        "review_rounds": {task["id"]: review_rounds.counts(task) for task in tasks},
    }
    counted = timing.call(activity.counts, slug)
    waiting = frozenset(checks.waiting(rows, tasks, limits, pending))
    green = frozenset(checks.green(tasks, passing))
    talk = talk_since_outcome(store, slug, rows)
    hives = registry.hives(store.redis)
    inside = fold.owners(store.redis, hives)
    detectors: list[Callable[[], list[health.Finding]]] = [
        lambda: live_binding.findings(store, slug),
        lambda: retire_watch.findings(store, slug),
        lambda: stall_watch.findings(store, slug),
        lambda: drain_watch.findings(store, slug, limits, now_ms()),
        lambda: launch_check.findings(store, slug, live_agents(agents, HerdrRuntime())),
        lambda: spawn_stall.findings(store, slug),
        lambda: harness_pin.findings(store, slug, now_ms()),
        lambda: step_starvation.findings(store, slug, now_ms()),
        lambda: night_watch.findings(store, slug),
        lambda: master_critical.findings(store, slug, now_ms()),
        lambda: timing.call(merge_stall.findings, store, slug, config.repo, now_ms()),
        lambda: prompt_backlog.findings(store, slug),
        lambda: urgent_hold.findings(store, slug),
        lambda: focus_unclaimed.findings(store, slug),
        lambda: order_waiting.findings(store, slug),
        lambda: ordered_placement_findings(store, slug),
        lambda: ordering_dependencies.findings(store, slug),  # pyright: ignore[reportUnknownArgumentType]
        lambda: placement_waits.findings(store, slug, now_ms()),
        lambda: master_hive_findings.findings(store, slug, config, now_ms()),
        lambda: master_google_findings.findings(store, slug),
        lambda: standing.findings(store.redis, slug, now_ms()),
        lambda: pane_watch.findings(store.redis, slug, now_ms()),
        lambda: early_ends.findings(store, slug),  # pyright: ignore[reportUnknownArgumentType]
        lambda: hive_writes.findings(store.redis, hives, inside),
        lambda: quiet_hives.findings(store.redis, now_ms(), hives, inside),
        lambda: missing_pods.findings(hives, now_ms(), inside),
        lambda: counted_leftovers.findings(store, slug, hives, now_ms()),
        lambda: missing_ledger.findings(store, now_ms()),
        lambda: slow_links.findings(hives, now_ms(), inside),
        lambda: restore_wait.findings(store, slug, now_ms()),
        lambda: fresh_wait.findings(store, slug, tasks, stamps or {}, now_ms()),
        lambda: lab_build.findings(store, slug, now_ms()),
        lambda: operator_grace.findings(store, slug, now_ms()),
    ]
    answers = at_once(*detectors) if LISTINGS.get() is not None else [detector() for detector in detectors]
    detected = [finding for found in answers for finding in found]
    snapshot = health_compute.Snapshot(ledger, rows, counted, limits, waiting, green, talk, detected)
    return Gathered(health_compute.compact(snapshot), agents)


def apply_findings(store: Any, slug: str, gathered: Gathered, found: list[health.Finding]) -> list[Any]:
    found = outage.hold_findings(store, slug, found, gathered.agents)
    if ledger_probe.holding(store, slug):
        found = [f for f in found if f.kind not in PAUSED_WHILE_SLOW]
    limits = gathered.snapshot.limits
    return verdict_store(store, slug).visible(found, now_ms(), limits.cooldown_minutes * 60_000)


def findings(
    store: Any,
    slug: str,
    config: Any,
    tasks: list[dict[str, Any]],
    events: list[Any],
    view: Any = None,
    stamps: dict[str, dict[str, Any]] | None = None,
) -> list[Any]:
    gathered = gather_findings(store, slug, config, tasks, events, view, stamps)
    return apply_findings(store, slug, gathered, health_compute.compute(gathered.snapshot))


def _health_rows(
    store: Any, slug: str, agents: list[AgentRecord], quiet: dict[str, int], at: int
) -> list[dict[str, Any]]:
    latest = activity.last_events(slug)
    failed = remote_control.failures(store, slug)
    names = [agent.name for agent in agents]
    waits = idle.waits(store.redis, slug, names)
    nudges = stale_nudge.last_each(store.redis, slug, names)
    states = store.redis.mget([store.key(slug, "pane-state", name) for name in names]) if names else []
    panes = dict(zip(names, states, strict=True))
    rows = []
    for agent in agents:
        started = launch_check.session_started_at(agent)
        last = latest.get(agent.name)
        minutes = (at - max(last, started)) // health.MINUTE_MS if last is not None else None
        if at - started <= STARTUP_GRACE_MS or quiet_gate.declared(waits[agent.name], at):
            minutes = None
        nudged = nudges[agent.name]
        rows.append(
            {
                **agent.__dict__,
                "quiet_minutes": quiet.get(agent.name),
                "tool_quiet_minutes": minutes,
                "last_nudge_minutes": None if nudged is None else (at - nudged) // health.MINUTE_MS,
                "pane_state": panes[agent.name],
                "remote_control_failure": failed.get(agent.name),
            }
        )
    return rows


def talk_since_outcome(store: RedisStore, slug: str, rows: list[dict[str, Any]]) -> dict[str, int]:
    names = [row["name"] for row in rows if row.get("lane") in WORKER_LANES]
    held = progress.Progress(store.redis, slug).read_each(names)
    return {name: mark.talk if mark.outcome_at else 0 for name, mark in held.items()}


def compact_limit(config: SwarmConfig) -> int:
    return config.compact_limit or int(os.environ.get("AGENTIHOOKS_COMPACT_LIMIT") or DEFAULT_COMPACT_LIMIT)


def done_today(tasks, events, since_ms):
    done = {t["id"] for t in tasks if t.get("state") == "done"}
    marked = {
        e["target"].removeprefix("tasks/") for e in events if e.get("kind") == "task done" and e["at"] >= since_ms
    }
    return len(done & marked)


def local_midnight_ms():
    return int(datetime.combine(date.today(), datetime.min.time()).timestamp() * 1000)


def doctor_report(store, slug):
    from scripts.doctor import loop

    doctor = store.peer(slug)
    if not doctor or doctor not in store.slugs():
        return {"slug": "", "state": "not running", "last_check": 0, "findings": 0}
    return {
        "slug": doctor,
        "state": store.config(doctor).state,
        "last_check": int(store.redis.hget(loop._timer_key(store, doctor), "last") or 0),
        "findings": store.redis.hlen(loop.verdicts(store, doctor).key),
    }


def handoff_rows(transfers_list, agents, recoveries=None):
    latest = {row["seat"]: row for row in transfers_list}
    occupant = {a["seat"]: a for a in agents if a.get("seat")}
    seats = sorted(set(latest) | set(occupant), key=lambda seat: (not seat.startswith("master@"), seat))
    rows = []
    for seat in seats:
        row, agent = latest.get(seat, {}), occupant.get(seat, {})
        awaiting = agent.get("name", "") if agent.get("state") == "awaiting-decision" else ""
        binding = row.get("binding", {}).get("state", "live" if agent else "")
        rows.append(
            {
                "seat": seat,
                "at": row.get("at", 0),
                "reason": row.get("reason", ""),
                "continuity": row.get("continuity", {}).get("state", ""),
                "binding": "awaiting decision" if awaiting else binding,
                "bound_at": row.get("binding", {}).get("at", 0),
                "successor": row.get("successor") or agent.get("name", ""),
                "awaiting": awaiting,
                **((recoveries or {}).get(seat, {})),
            }
        )
    return rows


def shape_report(tasks: list[dict], max_eng: int) -> dict:
    try:
        return plan_shape.report(tasks, max_eng)
    except SwarmError as exc:
        return {"error": str(exc)}


def _ruling(found):
    return {"state": found.ruling, "reason": found.ruling_reason, "by": found.ruled_by, "at": found.ruled_at}


def observations(store: RedisStore, slug: str, agents: list[AgentRecord]) -> dict[str, dict[str, Any]]:
    """What the page shows of each agent's state, by its name: its stored observation, else its heartbeat."""
    seen = observe.stored_each(store, slug, [agent.execution_id for agent in agents if agent.execution_id])
    unseen = [agent.name for agent in agents if agent.execution_id not in seen]
    beats = idle.heartbeats(store.redis, slug, unseen)
    return {
        agent.name: _observed(seen[agent.execution_id]) if agent.execution_id in seen else _beating(beats[agent.name])
        for agent in agents
    }


def _observed(found: observe.Classification) -> dict[str, Any]:
    return {
        "state": found.state.value,
        "terminal": found.terminal.value,
        "failure": found.failure.value,
        "confidence": found.confidence.value,
        "needs_operator": found.needs_operator,
        "observed_at": found.observed_at,
        "confirmed_at": found.confirmed_at,
        "sources": found.sources,
        **({"ruling": _ruling(found)} if found.ruling else {}),
    }


def _beating(beat: dict[str, Any] | None) -> dict[str, Any]:
    if not beat:
        return {"state": UNCLASSIFIED, "observed_at": None, "sources": {}}
    at = beat["at"] / 1000
    heartbeat = {"reading": observe.Reading.OK.value, "observed_at": at, "value": beat["state"]}
    return {"state": UNCLASSIFIED, "observed_at": at, "sources": {observe.Source.HEARTBEAT.value: heartbeat}}


def transport(agent: AgentRecord) -> dict:
    found = capabilities.of_agent(agent)
    return {"push_inbox": found.push_inbox, "native_terminal_attach": found.native_terminal_attach}


def wait_labels(store: RedisStore, slug: str, agents: list[AgentRecord]) -> list[str]:
    """Each agent's live declared wait as its kind and target, ``bare`` for a bare wait, or ``-`` without one."""
    held = idle.waits(store.redis, slug, [agent.name for agent in agents])
    return [_wait_label(held[agent.name]) for agent in agents]


def _wait_label(held: dict[str, Any] | None) -> str:
    if not held:
        return "-"
    on = held.get("on")
    return f"{on['kind']} {on['target']}" if on else "bare"


def live_agents(agents: list[AgentRecord], runtime: Runtime) -> list[AgentRecord]:
    from scripts.swarm.commands import hive_id

    names, here = runtime.live_names(), hive_id()
    return [
        a
        for a in agents
        if a.runtime_backend != "local"
        or reports.host(a)
        or (a.hive and a.hive != here and a.state not in TERMINAL_STATES)
        or a.name in names
    ]


def agent_hive(agent: AgentRecord) -> str:
    from scripts.swarm.commands import hive_id

    return agent.hive or reports.host(agent) or (hive_id() if agent.runtime_backend == "local" else "")


def agent_reads(store: RedisStore, slug: str, agents: list[AgentRecord]) -> dict[str, dict[str, Any]]:
    """What the page shows of each agent from the store, by its name, in as many requests for many agents as for one."""
    from scripts.hive import join_report

    names = [agent.name for agent in agents]
    state_since = hash_pages.picked(store.redis, store.key(slug, "state-since"), names)
    observed = observations(store, slug, agents)
    joined = join_report.read_each(store.redis, agents)
    inbox = InboxStore(store.redis)
    reached = inbox.reached(names)
    mail = [world.pending_mail_of(reached) for world in inbox.worlds()]
    return {
        name: {
            "state_since": int(state_since.get(name) or 0),
            "observation": observed[name],
            "hive_join": joined[name],
            "inbox": [
                {"text": item.text, "sender": item.sender, "state": item.state} for held in mail for item in held[name]
            ],
        }
        for name in names
    }


def lane_rows(state: dict[str, Any], config: SwarmConfig, agents: list[AgentRecord]) -> dict[str, dict[str, Any]]:
    """For each swarm lane its unfinished tasks in scope, the live worker agents whose task works in it, the share of
    those agents its weight gives it, never more than it can fill, and its intent line."""
    working = swarm_lanes.work_lanes(state)
    queued: dict[int, list[dict[str, Any]]] = {lane: [] for lane in lane_settings.LANES}
    for task in state.get("tasks", []):
        if task["id"] in working and not task.get("out_of_scope"):
            queued[working[task["id"]]].append(task)
    workers = [agent for agent in agents if agent.lane in LANES and agent.state not in TERMINAL_STATES]
    live = Counter(working[agent.task] for agent in workers if agent.task in working)
    share = _lane_shares(state, config, agents, queued, live)
    return {
        str(lane): {
            "tasks": len(tasks),
            "agents": live[lane],
            "share": share.get(lane, 0),
            "intent": config.lane_intents.get(lane, ""),
        }
        for lane, tasks in queued.items()
    }


def _lane_shares(
    state: dict[str, Any],
    config: SwarmConfig,
    agents: list[AgentRecord],
    queued: dict[int, list[dict[str, Any]]],
    live: Counter[int],
) -> dict[int, int]:
    """The seats each lane is owed, up to its live agents and the tasks the hub would offer now; a lane's tasks are
    judged only as far as its share asks, and none while no agent works."""
    if not live:
        return {}
    view = readiness.view_of(config, state, {agent.task for agent in agents if agent.state not in TERMINAL_STATES})
    claimable = {lane: filter(partial(readiness.offerable, view=view), tasks) for lane, tasks in queued.items()}
    found: Counter[int] = Counter()

    def room(lane: int, seats: int) -> int:
        found[lane] += len(list(islice(claimable[lane], max(0, seats - live[lane] - found[lane]))))
        return live[lane] + found[lane]

    wanting = [lane for lane in queued if room(lane, 1)]
    return swarm_lanes.shares(config.lane_weights, live.total(), wanting, room)


def status_report(
    store: RedisStore,
    slug: str,
    state: dict[str, Any],
    runtime: Runtime | None = None,
    view: Callable[[str], Any] | None = None,
    found: list[dict[str, Any]] | None = None,
    handed: int | None = None,
) -> dict[str, Any]:
    """The swarm as its page and `swarm status` show it, with every handoff transfer or the newest `handed`."""
    from hooks.context import agent_class
    from scripts.swarm import capacity, downscale, tick_activity

    config = store.config(slug)
    tasks = state.get("tasks", [])
    events, stamps = state.get("_meta", {}).get("events", []), state.get("_meta", {}).get("stamps", {})
    agents = [a.__dict__ for a in store.agents(slug)]
    visible = live_agents(store.agents(slug), runtime or HerdrRuntime())
    classes = {key: agent_class.of_agent(*key) for key in {(a.lane, a.profile) for a in visible}}
    held = front_door.held_seats(store, slug)
    active = lift.current(slug, now_ms())
    promotion = tick_master.read(store, slug)
    read = agent_reads(store, slug, visible)
    hive_named = hive_names.by_id(store.redis)
    quota_decision = capacity.shown(capacity.read(store, slug), config, plan_cap_floor.open_plans(tasks))
    placed = swarm_priority.placement_status(store, slug, now_ms())
    if found is None:
        with launch_check.showing(visible), swarm_priority.showing(placed):
            found = findings(store, slug, config, tasks, events, view, stamps)
    return {
        "config": {
            **config.__dict__,
            "name": swarm_name(config.code),
        },
        "agents": [
            {
                **a.__dict__,
                "agent_class": classes[a.lane, a.profile],
                "hive": (hive := agent_hive(a)),
                "hive_name": hive_named.get(hive, hive_names.UNNAMED) if hive else "",
                "status": agent_status(a),
                "promoted": a.name == promotion.get("promoted"),
                "state_since": read[a.name]["state_since"],
                "observation": read[a.name]["observation"],
                "capabilities": transport(a),
                "route": front_door.master_route(slug, a, held),
                "hive_join": read[a.name]["hive_join"],
                "gates": active.get(a.name, []),
                "inbox": read[a.name]["inbox"],
            }
            for a in visible
        ],
        "downscale": downscale.report(store, slug),
        "outages": outage.open_records(slug),
        "master_critical": master_critical.read(store, slug),
        "outbox": outbox.status(),
        "lab": lab_capacity.status(store, slug),
        "last_tick": int(store.redis.get(store.key(slug, "last-tick")) or 0),
        "last_tick_activity": tick_activity.read(store, slug),
        "history": [json.loads(row) for row in store.redis.lrange(store.key(slug, "history"), -HISTORY_SHOWN, -1)],
        "tasks": task_counts(tasks),
        "swarm_lanes": lane_rows(state, config, visible),
        "task_revisions": lifecycle.live_revisions(stamps, tasks),
        "spawns": store.spawns(slug),
        "findings": found,
        "launch_checks": launch_check.reports(store, slug, visible),
        "failed_launch_panes": failed_panes.report(store, slug),
        "auto_snapshot": auto_snapshot(config),
        "restored": store.restored(slug),
        "transfers": transfers.list_transfers(store, slug) if handed is None else transfers.recent(store, slug, handed),
        "handoffs": handoff_rows(transfers.latest_by_seat(store, slug), agents, recovery_cards.rows(store, slug)),
        "peer": store.peer(slug),
        "plan_shape": shape_report(tasks, config.max_eng),
        "ordering_dependencies": ordering_dependencies.read(store, slug),
        "ordered_placement": placed,
        "compact_limit": compact_limit(config),
        "done_today": done_today(tasks, events, local_midnight_ms()),
        "doctor": doctor_report(store, slug),
        "quota": quota_view.legacy_page(quota_decision),
        "quota_capacity": quota_view.page(quota_decision),
        "account_reconciliation": account_reconciliation.page(store, slug),
        "observability": telemetry.observability(store, slug),
        "execution_transition_latency_seconds": telemetry.Telemetry(store, slug).execution_transition_latency_seconds(),
        "transitions": telemetry.timelines(store, slug, [a.seat for a in store.agents(slug)]),
        "bottleneck": bottleneck.read(store, slug),
        "top_bottleneck": bottleneck_status.report(store, slug, now_ms()),
        "admission": admission.counts(placement_waits.read(store, slug)),
        "gates": [{**row, "kind": modes.label(row["kind"])} for row in gate_log.decisions(slug)],
        "gate_modes": {name: modes.label(mode) for name, mode in catalog.current(config.gates).items()},
        "master_affinity": affinity.report(store, slug, config, store.agents(slug)),
        "promotion": promotion,
        "overlays_available": overlays.available(),
    }
