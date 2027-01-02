"""The agent steps of the tick pass: reap, outages, strays, failed panes, orphans and session upkeep."""

# pyright: reportUnusedFunction=false

import json
import sys
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from importlib import import_module
from typing import Any, cast

from scripts.swarm import agent_reads, master_stall, operator_grace, seat_heads, waits
from scripts.swarm.store import SLAVE, AgentRecord, RedisStore
from scripts.swarm_v2 import stand_in
from scripts.tick import registry
from scripts.tick.adapters.calls import LedgerCalls, RuntimeCalls
from scripts.tick.deadline import Deadline
from scripts.tick.engine import SLOW
from scripts.tick.steps import AGENTS, DEADLINE, TASKS, CallStep, budgets, pass_domains

Get = Callable[[str], Any]
_IDENTITY_CONFLICT = "stale or changed execution identity"
ENDED = "ended"
RESUME_STARTER = "dead master resume"
_LEFT: dict[str, set[str]] = {}


def _reap(
    slug: str,
    store: Any,
    ledger: Any,
    runtime: Any,
    rows: dict[str, dict[str, Any]],
    now_ms: int,
    deadline: Deadline | None = None,
) -> list[str]:
    """Judge every agent of the swarm once, legacy and hub admitted.

    Agents whose record is finished while their session still runs come first, before the reads that take most of a
    slow pass: masters and slaves, whose seats they keep closed, then every other lane. Past ``deadline`` no further
    agent is judged: the rest come first in the next pass, counted in one closing action.
    """
    from scripts.hub import owned_leases
    from scripts.hub.reconciler import admitted_agents, hub_started, legacy_agents, retry_stops

    retried = tick.timing.timed(retry_stops, store, slug)
    live, rows = tick.timing.timed(tick._live_names, runtime), dict(rows)

    judging = tick._Reaping(slug, store, ledger, runtime, rows, live, now_ms)
    left = _LEFT.setdefault(slug, set())
    with agent_reads.one_pass(store, slug):
        finished = _still_running(store, slug, live)
        seated = [agent for agent in finished if agent.lane in (tick.MASTER, SLAVE)]
        others = [agent for agent in finished if agent.lane not in (tick.MASTER, SLAVE)]
        started = tick.timing.timed(hub_started, slug, finished)
        actions = retried + _judge_all(judging, seated, started, deadline)
        actions += _judge_all(judging, others, started, deadline)
        judged = {agent.name for agent in finished} - left
        if finished:
            agent_reads.relist()
        legacy = list(tick.timing.timed(legacy_agents, store, slug))
        tick.timing.timed(owned_leases.renew, store, slug, legacy, tick.LEASE_MS)
        admitted = list(tick.timing.timed(admitted_agents, store, slug, legacy))
        agents = [agent for agent in legacy + admitted if agent.name not in judged]
        left.intersection_update(agent.name for agent in agents)
        tick.timing.timed(agent_reads.load, store, slug)
        actions += _judge_all(judging, agents, frozenset(agent.name for agent in admitted), deadline)
    if left:
        actions.append(f"reap stopped at the pass deadline, {len(left)} of {len(agents)} agents left for the next pass")
    return actions


def _still_running(store: Any, slug: str, live: Any) -> list[AgentRecord]:
    """The agents whose record is finished while their session still runs."""
    if not live:
        return []
    listed = agent_reads.listed(store, slug)
    return [agent for agent in listed if agent.state == "finished" and agent.name in live]


def _judge_all(
    judging: Any, agents: list[AgentRecord], hub_owned: frozenset[str], deadline: Deadline | None
) -> list[str]:
    """Judge ``agents``, one task per pass worker, the tasks of those an earlier pass left over first, until the
    deadline passes; return the actions in agent order and keep the names not judged in ``_LEFT``."""
    if not agents:
        return []
    left = _LEFT[judging.slug]
    earlier = frozenset(left)
    left.update(agent.name for agent in agents)
    by_task: dict[str, list[int]] = {}
    for index, agent in enumerate(agents):
        by_task.setdefault(agent.task or agent.name, []).append(index)

    def one(indexes: list[int]) -> list[tuple[int, list[str]]]:
        """Return the actions judging each agent of one task took, in agent order, until the deadline passes."""
        judged: list[tuple[int, list[str]]] = []
        for index in indexes:
            if deadline is not None and deadline.expired:
                break
            agent = agents[index]
            judge = _reap_admitted if agent.name in hub_owned else tick._reap_agent
            judged.append((index, _judged(judging, agent, judge)))
            left.discard(agent.name)
        return judged

    tasks = sorted(by_task.values(), key=lambda indexes: earlier.isdisjoint(agents[index].name for index in indexes))
    with tick.ledger_probe.read_once():
        found = dict(pair for pairs in tick.pool.fan_out(one, tasks) for pair in pairs)
    return [action for index in sorted(found) for action in found[index]]


def _judged(judging: Any, agent: AgentRecord, judge: Callable[[Any, AgentRecord], list[str]]) -> list[str]:
    """Return the actions ``judge`` took on ``agent``, or one naming that its execution identity changed mid pass."""
    with tick.timing.acting(agent.name):
        try:
            return _kept_on_refusal(agent.name, judge(judging, agent))
        except tick.SwarmError as exc:
            if _IDENTITY_CONFLICT not in str(exc):
                raise
            print(f"reap skipped {agent.name}, its execution identity changed mid pass: {exc}", file=sys.stderr)
            return [f"skipped {agent.name}, its execution identity changed mid pass"]


def _kept_on_refusal(name: str, actions: list[str]) -> list[str]:
    """Report an agent whose drop the store refused as kept for the next pass, never as retired or lost."""
    from scripts.tick.steps.common import DROP_REFUSED

    return [f"kept {name}{DROP_REFUSED}" if action.endswith(DROP_REFUSED) else action for action in actions]


def _strays(slug: Any, config: Any, store: Any, runtime: Any) -> Any:
    """Live agent processes still carrying a name this swarm issued and retired: every holder is left over."""
    actions: list[str]
    recorded, actions = {a.name for a in store.agents(slug)}, []
    for name in sorted(runtime.live_names() - recorded):
        found = tick.parse(name)
        if not found or found.code != config.code or not store.names.entry(name).get("retired_at"):
            continue
        if found.kind == tick.MASTER and operator_grace.talks(slug, name, store.redis):
            actions.append(f"holding stray {name}: {operator_grace.TALKING}")
        elif runtime.reap_name(name):
            actions.append(f"reaped stray {name}")
        else:
            actions.append(f"could not reap stray {name}, retrying next tick")
    return actions


def _orphans(slug: Any, store: Any, ledger: Any, rows: Any) -> Any:
    known = {a.name for a in store.agents(slug)}
    actions: list[str] = []
    for task_id, row in rows.items():
        state = row.get("state")
        if state not in tick.ACTIVE:
            continue
        owner = row.get("claimed_by")
        generation = row.get("claim_generation")
        awaiting = row.get("awaiting")
        if owner in known:
            reason = "owner-known"
        elif store.claimant(slug, task_id) is not None:
            reason = "claim-held"
        elif tick.awaiting_merge(row):
            reason = "awaiting-merge"
        elif _reopen_orphan(slug, ledger, rows, task_id):
            actions.append(f"task {task_id} had no agent, reopened")
            reason = "reopened"
        else:
            reason = "state-changed"
        if state == "pr":
            print(
                f"orphan decision task={task_id} owner={owner!r} generation={generation!r} "
                f"awaiting={awaiting!r} reason={reason}",
                file=sys.stderr,
            )
    return actions


def _reopen_orphan(slug: Any, ledger: Any, rows: Any, task_id: str) -> bool:
    """Reopen a row whose agent is gone only while it still holds the claimant and claim generation the pass read."""
    row = rows[task_id]
    expected = {"claimed_by": row.get("claimed_by", ""), "claim_generation": row.get("claim_generation", 0)}
    return tick._reopen(slug, ledger, rows, task_id, expected)


def _restore_owner(slug: Any, store: Any, ledger: Any, rows: Any, agent: Any) -> None:
    row = rows.get(agent.task, {})
    if (
        tick._ended(agent, rows)
        or not tick._current_owner(agent, row)
        or not tick.timing.timed(store.ensure_claim, slug, agent, tick.LEASE_MS)
    ):
        return
    if row.get("out_of_scope") or row.get("state") not in ("open", "claimed", "pr"):
        return
    owner = row.get("claimed_by", "")
    if owner == agent.name and row["state"] != "open":
        return
    expected = {
        "claimed_by": owner,
        "claim_generation": row.get("claim_generation", 0),
        "awaiting": row.get("awaiting", ""),
    }
    fields = {"claimed_by": agent.name}
    if row["state"] == "open":
        fields["state"] = "pr" if row.get("pr_url") else "claimed"
    rows[agent.task] = tick.timing.timed(
        ledger.update_task, slug, agent.task, fields, if_state=(row["state"],), if_match=expected
    )


def _drop_remote(slug: Any, store: Any, ledger: Any, rows: Any, agent: Any, reason: Any) -> str:
    tick.master_retire.forget(store, slug, agent.name)
    tick._refund_parked(slug, store, rows, agent)
    return f"retired {agent.name}: {reason}" + tick._drop(slug, store, ledger, rows, agent)


def _remote_gone_reason(slug: str, store: Any, runtime: Any, agent: AgentRecord, now_ms: int) -> str:
    hives = tick.reports.Reports(store.redis)
    if tick._elsewhere(agent) and hives.vanished(agent, now_ms):
        return "its hive no longer lists it"
    if _unbound_past_window(slug, store, agent, now_ms):
        return "its pod never started"
    if not tick.reports.host(agent):
        return ""
    if hives.gone(agent) or runtime.observe(agent).state in {"dead", "exited"}:
        return "its hive pane is gone"
    return "its hive stopped reporting" if tick._hive_lost(slug, store, agent, now_ms) else ""


def _unbound_past_window(slug: str, store: Any, agent: AgentRecord, now_ms: int) -> bool:
    """Start the unbound window of a suspect Kubernetes attempt on the placeholder pod with no pod uid, and answer
    True once that window has lasted the lost window; the store clears the window when it retires the agent."""
    from scripts.swarm_v2.kubernetes.failures import PENDING_POD

    target = cast(dict[str, Any], agent.runtime_target)
    if agent.runtime_backend != "kubernetes" or agent.state != tick.SUSPECT:
        return False
    if target.get("pod_uid") or target.get("pod_name") != PENDING_POD:
        return False
    key = store.key(slug, "unbound-since")
    store.redis.hsetnx(key, agent.name, now_ms)
    return now_ms - int(store.redis.hget(key, agent.name)) >= tick.reports.LOST_MS


def _hive_lost(slug: Any, store: Any, agent: Any, now_ms: Any) -> bool:
    if agent.state == "finished":
        return tick.reports.Reports(store.redis).lost(agent, now_ms, tick.registry.LIVE_MS)
    if not tick.reports.Reports(store.redis).lost(agent, now_ms, tick.registry.QUIET_MS):
        return False
    if stand_in.keeps_record(store.redis, slug, agent):
        return False
    beat = tick.idle_state.heartbeat(store.redis, slug, agent.name)
    wait = _holding_wait(store, slug, tick.idle_state.wait(store.redis, slug, agent.name), now_ms)
    fresh = beat is not None and now_ms - beat["at"] <= tick.reports.LOST_MS
    return not fresh and (wait is None or wait["until"] <= now_ms)


def _retire_ended(slug: Any, store: Any, ledger: Any, runtime: Any, rows: Any, agent: Any, now_ms: Any) -> list[str]:
    from scripts.swarm.downscale_work import REASON

    if tick.master_retire.reason(store, slug, agent.name) != REASON:
        tick.master_retire.forget(store, slug, agent.name)
    retired = store.key(slug, "retired-process")
    removed = (
        tick.reports.Reports(store.redis).removed(agent, now_ms)
        or tick.retire_watch.reported_gone(store, agent, now_ms)
        or store.redis.hexists(retired, agent.name)
    )
    if not removed and not runtime.retire(agent, homes=tick.reaper.scratch_homes(slug, agent.task)):
        tick.retire_watch.failed(store, slug, agent.name, runtime.refusal(agent), now_ms)
        if not _handed_on(slug, store, agent, now_ms):
            return [f"could not retire {agent.name}, retrying next tick"]
    from scripts.tick.steps.common import DROP_REFUSED

    observed: list[AgentRecord] = store.agents_named(slug, [agent.name])
    if any(
        (a.started_at, a.execution_id, a.generation, a.task)
        != (agent.started_at, agent.execution_id, agent.generation, agent.task)
        for a in observed
    ):
        return [f"kept {agent.name}{DROP_REFUSED}"]
    store.redis.hset(retired, agent.name, now_ms)
    tick._refund_parked(slug, store, rows, agent)
    store.release(slug, agent.task, agent.name)
    if store.drop_agent(slug, agent.name, expected=agent) is False:
        return [f"kept {agent.name}{DROP_REFUSED}"]
    tick.master_retire.forget(store, slug, agent.name)
    row = rows.get(agent.task, {})
    goes_on = (
        tick._current_owner(agent, row)
        and bool(store.handoff(slug, agent.task))
        and row.get("state") in tick.ACTIVE
        and not tick.awaiting_merge(row)
    )
    if goes_on:
        goes_on = _reopen_orphan(slug, ledger, rows, agent.task)
    tick.exits.settle(tick.InboxStore(store.redis), agent.name, agent.seat if goes_on else "", "exited")
    return [f"retired {agent.name}"]


def _handed_on(slug: str, store: Any, agent: AgentRecord, now_ms: int) -> bool:
    """True for a finished master whose seat holds a later agent and whose retire has failed for the lost window."""
    if agent.lane != tick.MASTER or agent.state != "finished":
        return False
    later = any(
        other.seat == agent.seat and other.name != agent.name and other.started_at > agent.started_at
        for other in store.agents(slug)
    )
    raw = store.redis.hget(store.key(slug, "retire-failures"), agent.name)
    return later and bool(raw) and now_ms - json.loads(raw)["since"] >= tick.reports.LOST_MS


def _live_names(runtime: Any) -> Any:
    return runtime.live_names()


def _observe(runtime: Any, agent: Any) -> Any:
    return runtime.observe(agent)


def _elsewhere(agent: Any) -> bool:
    """A hub admitted agent names its hive before that hive records a host target."""
    from scripts.swarm.commands import hive_id

    return not agent.runtime_target and bool(agent.hive) and agent.hive != hive_id()


@dataclass(frozen=True)
class _Reaping:
    """What one reap pass judges every agent against."""

    slug: str
    store: RedisStore
    ledger: Any
    runtime: Any
    rows: dict[str, dict[str, Any]]
    live: Any
    now_ms: int


def _reap_agent(judging: _Reaping, agent: AgentRecord) -> list[str]:
    """Return the actions judging one agent: drop, retire, watch, refresh its lease or count it lost."""
    slug, store, ledger, runtime = judging.slug, judging.store, judging.ledger, judging.runtime
    rows, live, now_ms = judging.rows, judging.live, judging.now_ms
    with agent_reads.live():
        agent = operator_grace.due(store, slug, agent, agent.name in live, now_ms)
    if (
        agent.state == "awaiting-decision"
        or (agent.lane == tick.MASTER and agent.state == "starting")
        or _grace_held(judging, agent)
    ):
        return []
    if (gone := _remote_gone(judging, agent)) is not None:
        return gone
    ended = tick._ended(agent, rows) and not _claim_unwritten(judging, agent)
    if agent.state == "retiring" and not ended:
        return []
    if ended:
        with agent_reads.live():
            return tick.timing.timed(tick._retire_ended, slug, store, ledger, runtime, rows, agent, now_ms)
    if agent.runtime_backend != "local" or tick.reports.host(agent) or tick._elsewhere(agent):
        return tick.timing.timed(tick._watch_remote, slug, store, ledger, runtime, rows, agent, now_ms)
    if agent.name in live and agent.lane == tick.MASTER:
        if _paneless(judging, agent):
            return tick.timing.timed(_end_paneless, judging, agent)
        runtime.name_pane(agent)
        return tick.timing.timed(tick._watch_agent, slug, store, ledger, runtime, rows, agent, now_ms)
    if agent.name in live:
        tick.timing.timed(tick._restore_owner, slug, store, ledger, rows, agent)
        if tick._ended(agent, rows):
            with agent_reads.live():
                return tick.timing.timed(tick._retire_ended, slug, store, ledger, runtime, rows, agent, now_ms)
        return tick.timing.timed(tick._watch_agent, slug, store, ledger, runtime, rows, agent, now_ms)
    return _missing(judging, agent)


def _paneless(judging: _Reaping, agent: AgentRecord) -> bool:
    """Whether a live master has run on without its pane long enough to be held as gone, on values read again."""
    from scripts.swarm import lost_pane

    with agent_reads.live():
        return tick.timing.timed(lost_pane.due, judging.store, judging.slug, agent, judging.now_ms)


def _end_paneless(judging: _Reaping, agent: AgentRecord) -> list[str]:
    """End the process a master left over and let its seat resume in its own conversation, under the master launch
    lock so no other starter fills the seat meanwhile."""
    from scripts.swarm import lost_pane, master_lock

    slug, store, runtime = judging.slug, judging.store, judging.runtime
    with master_lock.held(store, slug, lost_pane.STARTER) as refused:
        if refused:
            return [refused]
        if lost_pane.holds(store, slug, agent, judging.now_ms):
            return []
        if not lost_pane.ended(agent, runtime, tick.reaper.scratch_homes(slug, agent.task)):
            tick.retire_watch.failed(store, slug, agent.name, runtime.refusal(agent), judging.now_ms)
            return [f"could not retire {agent.name}, retrying next tick"]
        return [lost_pane.ENDED.format(name=agent.name), *_missing(judging, agent, locked=True)]


def _paneless_away(judging: _Reaping, agent: AgentRecord) -> list[str] | None:
    """The actions on a master whose pane another hive reports gone, None when it goes as every other agent does."""
    from scripts.swarm import lost_pane

    slug, store = judging.slug, judging.store
    if agent.lane != tick.MASTER or not tick.reports.host(agent) or tick._ended(agent, judging.rows):
        return None
    if tick.deliberate_exit.recorded(store, slug, agent.name) or tick._hive_lost(slug, store, agent, judging.now_ms):
        return None
    return tick.timing.timed(lost_pane.away, store, slug, agent, judging.now_ms)


def _remote_gone(judging: _Reaping, agent: AgentRecord) -> list[str] | None:
    """The actions on an agent of another hive that is gone there, on values read again; None for one that is not, whose
    minutes without a pane start again when it is a master."""
    from scripts.swarm import lost_pane

    slug, store, ledger, rows, now_ms = judging.slug, judging.store, judging.ledger, judging.rows, judging.now_ms
    asked = (tick._remote_gone_reason, slug, store, judging.runtime, agent, now_ms)
    if tick.timing.timed(*asked):
        with agent_reads.live():
            if reason := tick.timing.timed(*asked):
                if not tick._ended(agent, rows) and tick.held_elsewhere.placed(slug, store, agent, now_ms):
                    store.refresh(slug, agent.task, agent.name, tick.LEASE_MS)
                    return []
                if (kept := _paneless_away(judging, agent)) is not None:
                    return kept
                return [tick.timing.timed(tick._drop_remote, slug, store, ledger, rows, agent, reason)]
    elif agent.lane == tick.MASTER and tick.reports.host(agent):
        lost_pane.found(store, slug, agent)
    return None


def _missing(judging: _Reaping, agent: AgentRecord, locked: bool = False) -> list[str]:
    """Keep the lease of a local agent with no live process while its recovery is pending, or count it lost past the
    startup grace once its recovery, read again, is still not pending. One whose detached launch still reserves its
    seat is not lost, however long that launch takes. A master is lost and resumed under the master launch lock, which
    a caller that is ``locked`` already holds."""
    from scripts.swarm import seat_launch

    slug, store, now_ms = judging.slug, judging.store, judging.now_ms
    grace = now_ms - max(agent.started_at, agent.launched_at) <= tick.STARTUP_GRACE_MS
    pending = tick.resume.recovery_pending(store, slug, agent)
    if not pending and (grace or (agent.state == "starting" and agent.seat in seat_launch.reserved(store, slug))):
        return []
    with agent_reads.live():
        if pending or tick.resume.recovery_pending(store, slug, agent):
            store.refresh(slug, agent.task, agent.name, tick.LEASE_MS)
            return []
        if agent.lane == tick.MASTER and not locked:
            return _lost_master(judging, agent)
        return tick.timing.timed(tick._lost, slug, store, judging.ledger, judging.runtime, judging.rows, agent, now_ms)


def _lost_master(judging: _Reaping, agent: AgentRecord) -> list[str]:
    """Resume or drop a dead master under the master launch lock, or name the starter that holds it; nothing once
    another start changed its record."""
    from scripts.swarm import master_lock

    slug, store = judging.slug, judging.store
    with master_lock.held(store, slug, RESUME_STARTER) as refused:
        if refused:
            return [refused]
        if agent not in store.agents(slug):
            return []
        return tick.timing.timed(
            tick._lost, slug, store, judging.ledger, judging.runtime, judging.rows, agent, judging.now_ms
        )


def _grace_held(judging: _Reaping, agent: AgentRecord) -> bool:
    """True for a live master that handed off while the operator still talks to it: it keeps its pane until he is
    done."""
    if agent.state != "finished":
        return False
    with agent_reads.live():
        return operator_grace.sits(judging.store, judging.slug, agent, agent.name in judging.live, judging.now_ms)


def _claim_unwritten(judging: _Reaping, agent: AgentRecord) -> bool:
    """True when only the claimant of its pass row, empty or a former holder, would end an agent that the claim store
    names now: it took the task over after the pass read that row. Only a starting agent and one launched since the
    pass began can be that new."""
    row = judging.rows.get(agent.task)
    unlaunched = agent.state == "starting" and not agent.launched_at
    launched_since = agent.state != tick.SUSPECT and agent.launched_at >= judging.now_ms
    if not row or not (unlaunched or launched_since):
        return False
    if tick._ended(agent, {agent.task: {**row, "claimed_by": agent.name}}):
        return False
    return cast(Any, judging.store).claimant(judging.slug, agent.task) == agent.name


def _reap_admitted(judging: _Reaping, agent: AgentRecord) -> list[str]:
    """Return the actions the reap step takes on one agent whose hive recorded its start: an agent whose work ended
    gets that hive's execution stop through ``_stop_ended``, and a settled agent is watched while its pane is live;
    its exit, its recovery and its lease stay with the hub lifecycle and reconciler until the lifecycle can no longer
    settle that exit."""
    slug, store = judging.slug, judging.store
    with agent_reads.live():
        agent = operator_grace.due(store, slug, agent, agent.name in judging.live, judging.now_ms)
    if (
        agent.state in {"awaiting-decision", "retiring"}
        or (agent.lane == tick.MASTER and agent.state == "starting")
        or _grace_held(judging, agent)
    ):
        return []
    with agent_reads.live():
        if tick._ended(agent, judging.rows) and not _claim_unwritten(judging, agent):
            return tick.timing.timed(_stop_ended, judging, agent)
    if agent.name not in judging.live:
        return []
    return tick.timing.timed(
        tick._watch_agent, slug, store, judging.ledger, judging.runtime, judging.rows, agent, judging.now_ms
    )


def _stop_ended(judging: _Reaping, agent: AgentRecord) -> list[str]:
    """Send the execution stop for ``agent``, whose work ended, to the hive that recorded its start, so that hive
    reaps it and the hub lifecycle settles its exit; one action when the stop went out or the bus refused it, none
    while the same stop is inside the bus dedupe window. Once the stop answers that the execution ended or that no
    hive recorded its start, and the hub lifecycle can no longer settle its exit, the agent is retired and dropped as
    an ended legacy agent is, and a drop the store took returns its hive slot as the lifecycle would."""
    from scripts.hive import execution_stop
    from scripts.hub.reconciler import settled_admitted, stop_admitted

    slug = judging.slug
    outcome = stop_admitted(slug, agent, ENDED, store=judging.store)
    if outcome == execution_stop.SENT:
        return [f"sent the stop for {agent.name} to its hive: its work {ENDED}"]
    if outcome.startswith(execution_stop.FAILED):
        return [f"could not send the stop for {agent.name}, retrying next tick: {outcome}"]
    if outcome in {execution_stop.ENDED, execution_stop.UNKNOWN} and settled_admitted(slug, agent):
        from scripts.hive.launch import release

        store, ledger, runtime, rows = judging.store, judging.ledger, judging.runtime, judging.rows
        retired = tick.timing.timed(tick._retire_ended, slug, store, ledger, runtime, rows, agent, judging.now_ms)
        if retired == [f"retired {agent.name}"]:
            release(store, slug, agent)
        return retired
    return []


def _lost(slug: Any, store: Any, ledger: Any, runtime: Any, rows: Any, agent: Any, now_ms: Any) -> list[str]:
    from scripts.tick.steps.common import DROP_REFUSED

    if tick.deliberate_exit.recorded(store, slug, agent.name):
        if not runtime.retire(agent, homes=tick.reaper.scratch_homes(slug, agent.task)):
            tick.retire_watch.failed(store, slug, agent.name, runtime.refusal(agent), now_ms)
            return [f"could not retire {agent.name}, retrying next tick"]
        dropped = tick._drop(slug, store, ledger, rows, agent, refund=True)
        if dropped != DROP_REFUSED:
            tick.deliberate_exit.take(store, slug, agent.name)
        return [f"retired {agent.name} after a deliberate terminate{dropped}"]
    if tick.dead_resume.reopen(slug, store, ledger, runtime, agent, now_ms):
        tick.dead_resume.note_resume(store, slug, agent, now_ms)
        return [f"resumed {agent.name}"]
    if agent not in store.agents(slug):
        return []
    if not runtime.retire(agent, homes=tick.reaper.scratch_homes(slug, agent.task)):
        tick.retire_watch.failed(store, slug, agent.name, runtime.refusal(agent), now_ms)
        return [f"could not retire {agent.name}, retrying next tick"]
    return [f"lost {agent.name}" + tick._drop(slug, store, ledger, rows, agent)]


def _watch_remote(slug: Any, store: Any, ledger: Any, runtime: Any, rows: Any, agent: Any, now_ms: Any) -> list[str]:
    tick.timing.timed(store.refresh, slug, agent.task, agent.name, tick.LEASE_MS)
    if runtime.observe(agent).state == "unknown":
        pending_launch = (
            (agent.state, agent.runtime_backend) == ("starting", "local")
            and agent.hive
            and not (agent.runtime_target or agent.launched_at)
            and (not (agent.harness or agent.transport) or now_ms - agent.started_at <= tick.STARTUP_GRACE_MS)
        )
        if agent.state == tick.SUSPECT or pending_launch:
            return []
        tick.timing.timed(store.put_agent, slug, tick.replace(agent, state=tick.SUSPECT))
        return [f"suspect {agent.name}: its runtime did not answer"]
    if agent.state == tick.SUSPECT:
        agent = tick.replace(agent, state="working")
        tick.timing.timed(store.put_agent, slug, agent)
    return tick.timing.timed(tick._watch_agent, slug, store, ledger, runtime, rows, agent, now_ms)


def _refusal_due(slug: Any, store: Any, rows: Any, agent: Any, observed: Any, now_ms: Any) -> bool:
    if not observed.content_refusal:
        return False
    row = rows.get(agent.task)
    if not row or row.get("claimed_by") != agent.name:
        return False
    with agent_reads.live():
        if tick._operator_at_pane(slug, store, agent, observed, now_ms):
            return False
    return tick.content_refusal.repeated(store, slug, agent, observed)


def _free_refused(slug: Any, store: Any, ledger: Any, runtime: Any, rows: Any, agent: Any, now_ms: Any) -> list[str]:
    if not tick.retire_watch.retire_unless_gone(
        store, runtime, agent, tick.reaper.scratch_homes(slug, agent.task), now_ms
    ):
        return [f"could not retire {agent.name} after repeated content refusals, retrying next tick"]
    tick.content_refusal.handoff(store, slug, agent, now_ms)
    dropped = tick._stop_hive(slug, store, agent, "refused", tick._drop(slug, store, ledger, rows, agent, refund=True))
    return [f"freed {agent.name} after repeated content refusals" + dropped]


def _free_revoked(slug: Any, store: Any, ledger: Any, runtime: Any, rows: Any, agent: Any, now_ms: Any) -> list[str]:
    account = f"{agent.harness} account {agent.account}"
    if agent.lane == tick.MASTER:
        tick.revoked_seats.recycle_master(slug, store, ledger, agent, now_ms)
        return [f"recycled master {agent.name} in its seat: {account} was revoked"]
    if not tick.retire_watch.retire_unless_gone(
        store, runtime, agent, tick.reaper.scratch_homes(slug, agent.task), now_ms
    ):
        return [f"could not retire {agent.name} on revoked {account}, retrying next tick"]
    tick.revoked_seats.worker_handoff(store, slug, agent, now_ms)
    dropped = tick._stop_hive(slug, store, agent, "revoked", tick._drop(slug, store, ledger, rows, agent, refund=True))
    return [f"freed the seat of {agent.name}: {account} was revoked" + dropped]


def _free_refused_login(
    slug: str, store: Any, ledger: Any, runtime: Any, rows: dict[str, dict[str, Any]], agent: AgentRecord, now_ms: int
) -> list[str]:
    """End a seat on a refused claude ai login with a runtime handoff, so its seat starts on the next login. A
    master that still answers the operator stays while he talks to it, and its slave with it, since a slave starts on
    the login of its master. A seat of another class goes on with its task and gets its claim back."""
    found = tick.revoked_seats.refused_login(store, slug, agent, now_ms)
    if found is None:
        return []
    slave = agent.lane == SLAVE
    lead = tick.revoked_seats.refused_master(store, slug, agent, now_ms) if slave else agent
    if lead and operator_grace.keeps(store, slug, lead, True, now_ms):
        return [f"holding {agent.name} in its seat, {lead.name} stays: {operator_grace.TALKING}"]
    text, said = tick.revoked_seats.seated_handoff(slug, agent, found), f"master login slot {found['slot']} was refused"
    if agent.lane == tick.MASTER:
        tick.master_retire.forget(store, slug, agent.name, said)
        master_stall.recycle(slug, store, ledger, agent, text, now_ms, tick.revoked_seats.REFUSED)
        return [f"recycled master {agent.name} in its seat: {said}"]
    homes = tick.reaper.scratch_homes(slug, agent.task)
    if not tick.retire_watch.retire_unless_gone(store, runtime, agent, homes, now_ms):
        return [f"could not retire {agent.name}, {said}, retrying next tick"]
    tick.transfers.record(store, slug, agent, tick.revoked_seats.REFUSED, text, now_ms)
    dropped = tick._drop(slug, store, ledger, rows, agent, refund=not slave)
    return [
        f"retired {agent.name}: {said}"
        + (dropped if slave else tick._stop_hive(slug, store, agent, "refused", dropped))
    ]


def _watch_agent(slug: Any, store: Any, ledger: Any, runtime: Any, rows: Any, agent: Any, now_ms: Any) -> list[str]:
    if tick.timing.timed(tick.revoked_seats.on_revoked, agent):
        with agent_reads.live():
            return tick.timing.timed(tick._free_revoked, slug, store, ledger, runtime, rows, agent, now_ms)
    if tick.timing.timed(tick.revoked_seats.refused_login, store, slug, agent, now_ms):
        with agent_reads.live():
            return tick.timing.timed(_free_refused_login, slug, store, ledger, runtime, rows, agent, now_ms)
    return tick._watch_idle(slug, store, ledger, runtime, rows, agent, now_ms)


def _watch_idle(
    slug: str,
    store: Any,
    ledger: Any,
    runtime: Any,
    rows: dict[str, dict[str, Any]],
    agent: Any,
    now_ms: int,
) -> list[str]:
    automated_gc: Any = import_module("scripts.swarm.automated_gc")

    observed = tick.timing.timed(tick._observe, runtime, agent)
    if tick.timing.timed(tick._refusal_due, slug, store, rows, agent, observed, now_ms):
        with agent_reads.live():
            return tick.timing.timed(tick._free_refused, slug, store, ledger, runtime, rows, agent, now_ms)
    tick.timing.timed(
        store.redis.set, store.key(slug, "pane-state", agent.name), observed.state, ex=tick.idle_state.BEAT_TTL_S
    )
    tick.timing.timed(tick.outage.mark_pane, store, slug, agent.name, observed.provider_error, now_ms)
    if observed.provider_error and not observed.prompt_title and not observed.typed:
        observed = tick.replace(observed, state=tick.idle_state.IDLE)
    if observed.state == tick.idle_state.WAITING:
        title = observed.prompt_title or "Waiting on input"
        same = agent.input_prompt == title
        began = tick.timing.timed(
            tick.input_wait.mark, store, slug, agent.name, now_ms, agent.input_ticks if same else 0
        )
        ticks = tick.elapsed.passes(now_ms - began)
        waiting = tick.replace(agent, input_prompt=title, input_ticks=ticks, idle_ticks=0)
        tick.timing.timed(store.put_agent, slug, waiting)
        return (
            tick.timing.timed(tick.master_questions.dismiss, slug, store, ledger, runtime, waiting, now_ms)
            if agent.lane == tick.MASTER
            else []
        )
    if agent.input_prompt:
        tick.timing.timed(tick.input_wait.clear, store, slug, agent.name)
        if agent.lane == tick.MASTER:
            tick.timing.timed(tick.master_questions.drop, store, slug, agent.name)
    agent = tick.replace(agent, input_prompt="", input_ticks=0)
    held = tick.timing.timed(tick.outage.held, store, slug, agent.name)
    exhausted, pending = _recovery(slug, store, agent, observed)
    if tick.timing.timed(tick._stuck_on_provider, slug, store, agent, observed, exhausted, now_ms):
        with agent_reads.live():
            return tick.timing.timed(tick._free_stuck, slug, store, ledger, runtime, rows, agent, now_ms)
    claimant = rows.get(agent.task, {}).get("claimed_by") == agent.name
    nudged: list[str] = tick._stale_nudge(slug, store, agent, observed, pending, now_ms) if claimant else []
    if agent.lane == tick.MASTER or (held and not exhausted):
        tick.timing.timed(tick.elapsed.hold, store, slug, tick.elapsed.IDLE_SINCE, agent.name, agent.idle_ticks)
        tick.timing.timed(store.put_agent, slug, agent)
        return nudged
    state = tick.idle_state.verdict(
        observed.state,
        tick.timing.timed(tick.idle_state.heartbeat, store.redis, slug, agent.name),
        _holding_wait(store, slug, tick.timing.timed(tick.idle_state.wait, store.redis, slug, agent.name), now_ms),
        now_ms,
    )
    if state in {tick.idle_state.WAITING, tick.idle_state.WORKING}:
        tick.timing.timed(store.put_agent, slug, tick.replace(agent, idle_ticks=0))
        return nudged
    if (
        tick.timing.timed(tick._operator_at_pane, slug, store, agent, observed, now_ms)
        or tick.timing.timed(tick.ledger_probe.holding, store, slug)
        or tick.timing.timed(automated_gc.owned, slug, agent)
    ):
        tick.timing.timed(tick.elapsed.hold, store, slug, tick.elapsed.IDLE_SINCE, agent.name, agent.idle_ticks)
        tick.timing.timed(store.put_agent, slug, agent)
        return nudged
    since = tick.timing.timed(
        tick.elapsed.start, store, slug, tick.elapsed.IDLE_SINCE, agent.name, now_ms, agent.idle_ticks
    )
    idle = tick.replace(agent, idle_ticks=tick.elapsed.passes(now_ms - since))
    tick.timing.timed(store.put_agent, slug, idle)
    who = tick.Who(name=agent.name, task=agent.task)
    tick.timing.timed(
        tick.gate_log.append,
        slug,
        tick.gate_log.Row.of(tick.IDLE_TICKS, "count", who, reason=f"idle tick {idle.idle_ticks}", now_ms=now_ms),
    )
    if tick.timing.timed(tick.resume.recovery_holds, store, slug, agent, now_ms):
        return nudged
    if idle.idle_ticks >= tick.IDLE_KILL_TICKS and _retired_idle(slug, store, runtime, idle, observed, now_ms):
        why = (
            f"; outage recovery could not proceed: {tick.timing.timed(tick.resume.recovery_blocker, store, slug, agent)}"
            if pending
            else ""
        )
        dropped = tick.timing.timed(tick._drop, slug, store, ledger, rows, idle, refund=True)
        tick.timing.timed(tick._stop_hive, slug, store, idle, "idle", dropped)
        return nudged + [f"stalled {agent.name}" + dropped + why]
    return nudged


def _recovery(slug: str, store: Any, agent: AgentRecord, observed: Any) -> tuple[bool, bool]:
    """Whether outage recovery of ``agent`` is spent and whether it is pending, read again under a provider error."""
    with agent_reads.live() if observed.provider_error else nullcontext():
        exhausted = tick.timing.timed(tick.resume.recovery_exhausted, store, slug, agent)
        return exhausted, tick.timing.timed(tick.resume.recovery_pending, store, slug, agent)


def _retired_idle(slug: str, store: Any, runtime: Any, agent: AgentRecord, observed: Any, now_ms: int) -> bool:
    """Whether ``agent``, idle past the kill count, still reads idle on values read again and was retired."""
    with agent_reads.live():
        if not tick.timing.timed(_idle_live_or_cleared, slug, store, agent, observed, now_ms):
            return False
        return tick._retire_or_stop(slug, runtime, agent, "idle", store)


def _idle_live_or_cleared(slug: str, store: Any, agent: AgentRecord, observed: Any, now_ms: int) -> bool:
    """True when ``agent`` is still idle, unprompted and past its recovery hold on values read again from the store,
    so one that landed after the pass read its snapshot keeps the agent; a beat or wait also clears its idle count."""
    state = tick.idle_state.verdict(
        observed.state,
        tick.timing.timed(tick.idle_state.heartbeat, store.redis, slug, agent.name),
        _holding_wait(store, slug, tick.timing.timed(tick.idle_state.wait, store.redis, slug, agent.name), now_ms),
        now_ms,
    )
    if state in {tick.idle_state.WAITING, tick.idle_state.WORKING}:
        tick.timing.timed(store.put_agent, slug, tick.replace(agent, idle_ticks=0))
        return False
    return not (
        tick.timing.timed(tick._operator_at_pane, slug, store, agent, observed, now_ms)
        or tick.timing.timed(tick.resume.recovery_holds, store, slug, agent, now_ms)
    )


def _holding_wait(store: Any, slug: str, found: Any, now_ms: int) -> Any:
    """The declared wait ``found`` as the idle count reads it: a checked wait only while the last completed waits end
    pass, which ends a checked wait once its target resolves, ran within the idle retirement window, or, before any
    pass completed, within that window of the wait's declaration."""
    if not isinstance(found, dict):
        return found
    held = cast(dict[str, Any], found)
    if not held.get("on"):
        return held
    ended = waits.ended_at(store, slug)
    if now_ms - (held["at"] if ended is None else ended) < tick.IDLE_KILL_MS:
        return held
    return None


def _stale_nudge(slug: str, store: Any, agent: AgentRecord, observed: Any, pending: bool, now_ms: int) -> list[str]:
    """An open swarm outage and a pending recovery belong to provider recovery; an agent due for retirement gets none."""
    if agent.lane == tick.MASTER or not agent.task or pending or tick.timing.timed(tick.outage.open_records, slug):
        return []
    if tick.timing.timed(
        tick.elapsed.due, store, slug, tick.elapsed.IDLE_SINCE, agent.name, now_ms, agent.idle_ticks, tick.IDLE_KILL_MS
    ):
        return []
    if tick.timing.timed(tick._operator_at_pane, slug, store, agent, observed, now_ms) or tick.timing.timed(
        tick.ledger_probe.holding, store, slug
    ):
        return []
    return tick.stale_nudge.nudge(tick.InboxStore(store.redis), slug, agent, observed.provider_error, now_ms)


def _stuck_on_provider(slug: Any, store: Any, agent: Any, observed: Any, exhausted: Any, now_ms: Any) -> bool:
    if agent.lane == tick.MASTER or not observed.provider_error:
        return False
    with agent_reads.live():
        if tick._operator_at_pane(slug, store, agent, observed, now_ms):
            return False
        if exhausted:
            return True
        state = tick.idle_state.verdict(
            observed.state,
            tick.idle_state.heartbeat(store.redis, slug, agent.name),
            _holding_wait(store, slug, tick.idle_state.wait(store.redis, slug, agent.name), now_ms),
            now_ms,
        )
    return state == tick.idle_state.IDLE and tick.outage.held_past_limit(store, slug, agent.name, now_ms)


def _free_stuck(slug: Any, store: Any, ledger: Any, runtime: Any, rows: Any, agent: Any, now_ms: Any) -> list[str]:
    if not tick.retire_watch.retire_unless_gone(
        store, runtime, agent, tick.reaper.scratch_homes(slug, agent.task), now_ms
    ):
        store.put_agent(slug, agent)
        return [f"could not retire {agent.name}, stuck on a provider error, retrying next tick"]
    tick.resume.free_seat(store, slug, agent, now_ms)
    tick.outage.clear_pane(store, slug, agent.name)
    dropped = tick._stop_hive(slug, store, agent, "stuck", tick._drop(slug, store, ledger, rows, agent, refund=True))
    return [f"freed the seat of {agent.name}, stuck on a provider error" + dropped]


def _operator_at_pane(slug: Any, store: Any, agent: Any, observed: Any, now_ms: Any) -> bool:
    """The idle count holds while the pane's input line holds text or the operator prompted it inside the quiet window."""
    last = tick.idle_state.last_prompt(store.redis, slug, agent.name)
    return bool(observed.typed) or (last is not None and now_ms - last < tick.wake.quiet_ms(tick.os.environ))


def _conversations(slug: str, store: Any, runtime: Any) -> None:
    """Record each paned agent's current conversation, fanned out over the pass workers."""
    local = runtime.conversations()
    found: dict[str, str] = {**(local or {}), **tick.reports.Reports(store.redis).conversations()}

    def one(agent: AgentRecord) -> None:
        """Pin and record the conversation the pane of ``agent`` reports."""
        if agent.state in {"finished", "awaiting-decision"} or not agent.pane_id:
            return
        pane = tick.reports.pane_key(agent)
        if pane not in found and (
            local is None or tick.reports.host(agent) or tick.resume.recovery_pending(store, slug, agent)
        ):
            return
        current = found.get(pane, "")
        if current:
            tick.context_recycle.follow_limit(current, slug, store.config(slug).compact_limit)
        if current and current != agent.conversation_id:
            store.put_agent(slug, tick.replace(agent, conversation_id=current))
            store.names.note(agent.name, session_id=current)

    tick.pool.fan_out(one, store.agents(slug))


def _session_models(slug: Any, store: Any) -> Any:
    listed = store.agents(slug)
    for agent in listed:
        reported = tick.session_model.apply(agent, tick.session_model.get(store.redis, slug, agent.name))
        if reported != agent and not seat_heads.superseded(agent, listed):
            store.put_agent(slug, reported)


def _reap_step(tick: Any, get: Get) -> Any:
    tools, deadline = get("tools"), get(DEADLINE)
    return tick.skip_refused(
        _reap,
        get("slug"),
        get("store"),
        LedgerCalls(tools.ledger, deadline),
        RuntimeCalls(tools.runtime, deadline),
        get("rows"),
        get("now_ms"),
        deadline,
    )


def _recover_outages(tick: Any, get: Get) -> Any:
    return tick.skip_refused(
        tick.resume.recover_outages,
        get("slug"),
        get("store"),
        get("ledger"),
        get("runtime"),
        get("rows"),
        get("now_ms"),
    )


def _strays_step(tick: Any, get: Get) -> Any:
    return tick.skip_refused(_strays, get("slug"), get("config"), get("store"), get("runtime"))


def _failed_panes(tick: Any, get: Get) -> Any:
    return tick.skip_refused(tick.failed_panes.sweep, get("slug"), get("store"), get("runtime"), get("now_ms"))


def _orphans_step(tick: Any, get: Get) -> Any:
    return tick.skip_refused(_orphans, get("slug"), get("store"), get("ledger"), get("rows"))


def _conversations_step(tick: Any, get: Get) -> Any:
    return tick.skip_refused(_conversations, get("slug"), get("store"), get("runtime"))


def _session_models_step(tick: Any, get: Get) -> Any:
    return tick.skip_refused(_session_models, get("slug"), get("store"))


def _transfers(tick: Any, get: Get) -> list[str]:
    actions: list[str] = (
        tick.skip_refused(tick.transfers.observe, get("store"), get("slug"), get("runtime").live_names()) or []
    )
    actions.extend(tick.skip_refused(tick.transfers.prune, get("store"), get("slug"), tick.transfers.now_ms()) or [])
    return actions


LISTED = budgets.OBSERVED
ROWS = pass_domains("rows")

STEPS = (
    CallStep(
        "reap",
        "agents",
        _reap_step,
        LISTED,
        frozenset({AGENTS}) | ROWS,
        frozenset({AGENTS, TASKS}),
        lane=CallStep.lane,
        effects=frozenset({"ledger", "runtime", "inbox"}),
        feature="swarm-tick-agents-reap",
    ),
    CallStep("recover outages", "agents", _recover_outages, LISTED, ROWS),
    CallStep(
        "strays",
        "agents",
        _strays_step,
        frozenset({"recover master", "drained resume"}),
        pass_domains("config"),
        lane=SLOW,
    ),
    CallStep("failed panes", "agents", _failed_panes, lane=SLOW),
    CallStep(
        "orphans",
        "tasks",
        _orphans_step,
        frozenset({"reap", "drained resume"}),
        frozenset({TASKS}) | pass_domains("config", "rows"),
        frozenset({TASKS}),
        kept=True,
        feature="swarm-tick-events-orphans",
    ),
    CallStep("conversations", "close", _conversations_step, lane=SLOW),
    CallStep("session models", "close", _session_models_step, lane=SLOW),
    CallStep("handoff transfers", "close", _transfers),
)

for _step in STEPS:
    registry.register(_step)

tick: Any = import_module("scripts.swarm.tick")
