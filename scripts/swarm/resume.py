"""Restore saved conversations and retain failed resumes for an explicit decision."""

import json
import os
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any

from scripts import agent_choice
from scripts.handoff import transfers
from scripts.swarm import deliberate_exit, expert_launch, fencing, idle, outage, profile_choice, prompt, spawn_counts
from scripts.swarm.ledger_client import pass_state
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmError
from scripts.swarm_ledger import ledger_workspace

if TYPE_CHECKING:
    from scripts.swarm.tick import Ledger, Runtime

AWAITING = "awaiting-decision"
RESUMED, FRESH, REFUSED = "resumed", "fresh", "refused"
KUBERNETES = "kubernetes"
RECOVERY_REQUESTS = "recovery-requests"
RESUME, NATIVE, CONTEXT = "resume", "native", "context"
CHOICES = (RESUME, NATIVE, CONTEXT, FRESH)
UNCHOSEN = "Choose native, context, fresh or resume"
LOCAL_CONTEXT = (
    "a local swarm keeps no checkpoint to continue from; a fresh start primes the successor with the seat handoff"
)
REOPENED = "own conversation reopened"
RESTORED = (
    "The swarm {slug} was restored from a snapshot and reopened this conversation of yours as {name}, on task {task}. "
    "Time passed and other agents may have moved the work. Before acting, re-read {sources}, then continue from what "
    "they say."
)


@dataclass(frozen=True)
class Outcome:
    name: str
    lane: str
    task: str
    outcome: str
    reason: str
    conversation_id: str = ""
    at: int = 0
    transfer: str = ""
    decided: bool = False
    awaited_at: int = 0


def account_quota(harness, account):
    return agent_choice.account_has_quota(harness, account, dict(os.environ))


def quota_ignored(harness, account):
    return True


def _master_login_blocker(name: str) -> str:
    from scripts import master_claude_login, master_logins
    from scripts.routing import reservation

    now, leaves = time.time(), reservation.master_leaves()
    if any(
        master_logins.usage(account, now)[1] < leaves
        and not reservation.primary_reserved(account, master_logins.week_left(account, now), os.environ)
        for account in master_claude_login.free(name)
    ):
        return ""
    return "no free stored master login slot above its drain line and outside the primary reserve"


def blocker(
    agent: AgentRecord,
    worktree: str,
    exists: Callable[[str], bool] = os.path.isdir,
    has_quota: Any = account_quota,
) -> str:
    """Why the agent cannot reopen its own conversation; empty when it can."""
    from scripts.swarm_v2 import front_door

    if not agent.conversation_id:
        return "no conversation id"
    if not worktree:
        return "no worktree"
    if not exists(worktree):
        return "worktree gone"
    if (
        agent.lane == MASTER
        and agent.harness == "claude"
        and agent.profile == "master"
        and front_door.holds(agent.seat.removeprefix("master@"), agent.seat)
    ):
        return _master_login_blocker(agent.name)
    if agent.account and has_quota(agent.harness, agent.account) is False:
        return f"account {agent.account} out of quota"
    return ""


def restored_text(slug: str, agent: AgentRecord, ledger: object) -> str:
    sources = f"the ledger, printed by {ledger}"
    if agent.lane == expert_launch.LANE:
        sources = f"your mission, printed by agentihooks swarm {slug} expert mission, and the recap of your seat"
    elif agent.lane != MASTER:
        folder = ledger_workspace.named(slug, agent)
        sources = f"your task folder {folder} (steering.md, progress.md, proof.md) and {sources}"
    return RESTORED.format(slug=slug, name=agent.name, task=agent.task, sources=sources)


def occupants_first(store: RedisStore, agents: list[AgentRecord]) -> list[AgentRecord]:
    return sorted(agents, key=lambda a: bool(a.seat) and store.seats.occupant(a.seat).occupant != a.name)


def waiting_peer(store: RedisStore, slug: str, agent: AgentRecord) -> str:
    if not agent.seat:
        return ""
    occupant = store.seats.occupant(agent.seat).occupant
    if occupant == agent.name:
        return ""
    waiting = any(a.name == occupant and a.state == AWAITING for a in store.agents(slug))
    return occupant if waiting else ""


def reopen(
    store: RedisStore,
    slug: str,
    worktrees: dict[str, str],
    runtime: Any,
    now_ms: int,
    ledger: object,
    has_quota: object = account_quota,
) -> list["Outcome"]:
    context = RestoreContext(runtime, now_ms, ledger, has_quota)
    store.redis.set(store.key(slug, "restore-worktrees"), json.dumps(worktrees))
    outcomes = []
    for agent in occupants_first(store, store.agents(slug)):
        if agent.state == "finished":
            continue
        worktree = store.config(slug).repo if agent.lane == MASTER else worktrees.get(agent.name, "")
        text = store.handoff(slug, agent.task) or transfers.last_handoff(store, slug, agent.task)
        transfer = transfers.record(store, slug, agent, "restore", text, now_ms)
        outcomes.append(_attempt(store, slug, agent, worktree, context, transfer))
    store.put_restored(slug, [asdict(o) for o in outcomes])
    return outcomes


@dataclass(frozen=True)
class RestoreContext:
    runtime: object
    at: int
    ledger: object
    has_quota: object = account_quota


def continuity_text(slug: str, agent: AgentRecord, transfer: dict[str, Any]) -> str:
    display = {**transfer, "next": transfers.normalized_next(slug, agent, transfer["next"])}
    text = transfers.priming(slug, display, seated=bool(agent.seat))
    return f"{prompt.SEAT_BRIEF}\n{text}" if agent.seat else text


def _attempt(
    store: RedisStore, slug: str, agent: AgentRecord, worktree: str, context: "RestoreContext", transfer: dict
) -> "Outcome":
    if peer := waiting_peer(store, slug, agent):
        store.put_agent(slug, replace(agent, state="finished"))
        reason = f"seat {agent.seat} already waits on {peer}"
        return Outcome(
            agent.name, agent.lane, agent.task, REFUSED, reason, agent.conversation_id, context.at, transfer["id"]
        )
    if agent.seat:
        if store.seats.occupant(agent.seat).occupant != agent.name:
            store.seats.occupy(agent.seat, agent.name, context.at)
        transfers.attach(store, slug, agent)
    why = blocker(agent, worktree, has_quota=context.has_quota)
    if not why:
        try:
            placed = context.runtime.resume(
                store.ensure_code(slug),
                agent,
                restored_text(slug, agent, context.ledger) + "\n" + continuity_text(slug, agent, transfer),
            )
        except Exception as exc:
            why = f"resume failed to start: {exc}"
        else:
            agent = replace(
                agent,
                pane_id=placed.pane_id,
                account=placed.account or agent.account,
                model=placed.model or agent.model,
                effort=placed.effort or agent.effort,
                model_source=placed.model_source,
                model_confidence=placed.model_confidence,
                launched_at=placed.launched_at or context.at,
                idle_ticks=0,
                state="working",
            )
    if why:
        agent = replace(agent, state=AWAITING)
        store.put_agent(slug, agent)
    else:
        spawn_counts.placed(store, slug, agent, context.runtime)
    live = context.runtime.live_names() if context.runtime else set()
    transfers.observe(store, slug, live)
    return Outcome(
        agent.name,
        agent.lane,
        agent.task,
        AWAITING if why else RESUMED,
        why or REOPENED,
        agent.conversation_id,
        context.at,
        transfer["id"],
    )


def decide(store, slug: str, name: str, choice: str, runtime, now_ms: int, ledger) -> Outcome:
    agent = next((a for a in store.agents(slug) if a.name == name), None)
    if agent is None or agent.state != AWAITING:
        raise SwarmError("This agent is not awaiting a restore decision")
    if agent.execution_id and agent.runtime_backend == KUBERNETES:
        return requested(store, slug, agent, choice, now_ms)
    if choice == CONTEXT:
        raise SwarmError(LOCAL_CONTEXT)
    previous = next(r for r in store.restored(slug) if r["name"] == name)
    if choice == "fresh":
        transfers.fresh(store, slug, previous["transfer"], now_ms)
        store.put_agent(slug, replace(agent, state="finished"))
        if agent.lane != MASTER:
            ledger.update_task(slug, agent.task, {"state": "open", "claimed_by": ""})
        outcome = Outcome(
            name,
            agent.lane,
            agent.task,
            FRESH,
            "Fresh start explicitly chosen",
            at=now_ms,
            transfer=previous["transfer"],
        )
    elif choice in (RESUME, NATIVE):
        from scripts.swarm.snapshot import ledger_source

        worktrees = json.loads(store.redis.get(store.key(slug, "restore-worktrees")) or "{}")
        worktree = store.config(slug).repo if agent.lane == MASTER else worktrees.get(name, "")
        lost = blocker(agent, worktree, has_quota=quota_ignored)
        if choice == NATIVE and lost:
            raise SwarmError(lost)
        outcome = _attempt(
            store,
            slug,
            agent,
            worktree,
            RestoreContext(runtime, now_ms, ledger_source(slug)),
            transfers.get(store, slug, previous["transfer"]),
        )
    else:
        raise SwarmError(UNCHOSEN)
    outcome = replace(
        outcome, decided=outcome.outcome != AWAITING, awaited_at=previous.get("awaited_at") or previous["at"]
    )
    store.put_restored(slug, [asdict(outcome) if r["name"] == name else r for r in store.restored(slug)])
    return outcome


def requested(store, slug: str, agent, choice: str, now_ms: int) -> Outcome:
    """A Pod attempt's choice is only requested here; the controller applies it under its lease on its next pass,
    and a repeated request for the same attempt replaces the pending one instead of queueing a second."""
    if choice not in CHOICES:
        raise SwarmError(UNCHOSEN)
    store.redis.hset(store.key(slug, RECOVERY_REQUESTS), agent.execution_id, choice)
    reason = f"Recovery requested: {choice}"
    return Outcome(agent.name, agent.lane, agent.task, AWAITING, reason, agent.conversation_id, now_ms)


RECOVERY = "outage-resumes"
RECOVERY_ATTEMPTS = 3
RECOVERY_HOLD_MS = 10 * 60 * 1000
STUCK_HANDOFF = """## Intent
Continue task {task}; the swarm retired {name} while its turns kept failing on a provider error.

## Done
unknown: {name} left no handoff document; its task folder records its steps and evidence.

## Stopped at
Its pane showed this provider error: {error}

## Decisions and promises
unknown: none recorded outside the task folder and the ledger.

## Next
Read the task folder {folder} (steering.md, progress.md, proof.md) and the ledger task {task}, then continue the task.

## Read first
{folder}/progress.md

<!-- handoff complete -->
"""


def _recovery_record(store, slug, agent):
    raw = store.redis.hget(store.key(slug, RECOVERY), agent.name)
    return json.loads(raw) if raw else {}


@dataclass(frozen=True)
class PassReads:
    """What outage tracking reads once per pass: the listed agents' recovery records, the fencing claims section,
    each candidate task's claim holder and each candidate seat's occupant."""

    claims: dict[str, Any]
    holders: dict[str, str | None]
    occupants: dict[str, str]
    records: dict[str, dict[str, Any]]


def _candidate(agent: AgentRecord, rows: dict[str, Any]) -> bool:
    task = rows.get(agent.task, {})
    if agent.lane == MASTER or agent.state != "working":
        return False
    return not task.get("done") and task.get("state") in {"claimed", "pr"} and task.get("claimed_by") == agent.name


def _pass_reads(
    store: RedisStore, slug: str, candidates: list[AgentRecord], claims: dict[str, Any], listed: list[AgentRecord]
) -> PassReads:
    names = [agent.name for agent in listed]
    tasks = sorted({agent.task for agent in candidates})
    seats = sorted({agent.seat for agent in candidates if agent.seat})
    found: list[Any] = []
    if names or tasks:
        with store.redis.pipeline() as pipe:
            if names:
                pipe.hmget(store.key(slug, RECOVERY), names)
            if tasks:
                pipe.mget([store.key(slug, "claim", task) for task in tasks])
            for seat in seats:
                pipe.hget(store.seats.key(seat), "occupant")
            found = pipe.execute()
    raw = found.pop(0) if names else []
    holders = found.pop(0) if tasks else []
    return PassReads(
        claims,
        dict(zip(tasks, holders)),
        {seat: occupant or "" for seat, occupant in zip(seats, found)},
        {name: json.loads(value) if value else {} for name, value in zip(names, raw)},
    )


def _recovery_owner(agent: AgentRecord, rows: dict[str, Any], now_ms: int, reads: PassReads) -> bool:
    if not _candidate(agent, rows):
        return False
    if reads.holders.get(agent.task) != agent.name:
        return False
    if agent.seat and reads.occupants.get(agent.seat, "") != agent.name:
        return False
    claim = reads.claims.get(agent.task)
    if not claim:
        return not agent.execution_id or agent.runtime_backend == "local"
    return (
        claim["state"] == "active"
        and claim["holder"] == agent.name
        and claim["execution_id"] == agent.execution_id
        and claim["execution_generation"] == agent.generation
        and claim["lease_deadline_ms"] > now_ms
    )


def _recovery_identity(agent: AgentRecord, claims: dict[str, Any]) -> list[Any]:
    claim = claims.get(agent.task)
    generation = claim["generation"] if claim else 0
    return [agent.task, agent.seat, agent.execution_id, agent.generation, generation]


def track_outages(slug: str, store: RedisStore, runtime: "Runtime", rows: dict, now_ms: int) -> None:
    records = outage.read(slug)
    key = store.key(slug, RECOVERY)
    live = runtime.live_names()
    agents = store.agents(slug)
    claims = fencing.read_claims(store, slug)
    reads = _pass_reads(store, slug, [agent for agent in agents if _candidate(agent, rows)], claims, agents)
    owners = {agent.name for agent in agents if _recovery_owner(agent, rows, now_ms, reads)}
    seen = idle.heartbeats_and_waits(store.redis, slug, sorted(owners))
    for agent in agents:
        previous = reads.records[agent.name]
        if agent.name not in owners:
            if previous:
                store.redis.hdel(key, agent.name)
            continue
        heartbeat, waiting = seen[agent.name]
        started = max(agent.started_at, agent.launched_at)
        last_work = max(started, (heartbeat or {}).get("at", 0))
        if previous.get("state") == "pending":
            last_work = started
        episodes = sorted(
            [record["kind"], record["started_at"]]
            for record in records.values()
            if record["ended_at"] is None or record["ended_at"] >= last_work
        )
        if not episodes:
            if previous.get("state") == "pending":
                previous["state"] = "done"
                store.redis.hset(key, agent.name, json.dumps(previous))
            continue
        identity = _recovery_identity(agent, claims)
        if previous.get("episodes") == episodes and previous.get("identity") == identity:
            continue
        observed = runtime.observe(agent)
        state = idle.verdict(observed.state, heartbeat, waiting, now_ms)
        stalled = agent.name not in live or bool(observed.provider_error) or state == idle.IDLE
        if not stalled and any(record["ended_at"] is None for record in records.values()):
            continue
        store.redis.hset(
            key,
            agent.name,
            json.dumps(
                {
                    "identity": identity,
                    "episodes": episodes,
                    "attempts": 0,
                    "state": "pending" if stalled else "done",
                    "last_at": 0,
                }
            ),
        )


def recovery_pending(store: RedisStore, slug: str, agent: AgentRecord) -> bool:
    record = _recovery_record(store, slug, agent)
    return (
        record.get("state") == "pending"
        and record["attempts"] < RECOVERY_ATTEMPTS
        and record["identity"] == _recovery_identity(agent, fencing.read_claims(store, slug))
        and not deliberate_exit.recorded(store, slug, agent.name)
    )


def recovery_exhausted(store: RedisStore, slug: str, agent: AgentRecord) -> bool:
    record = _recovery_record(store, slug, agent)
    return record.get("state") == "exhausted" and record["identity"] == _recovery_identity(
        agent, fencing.read_claims(store, slug)
    )


def recovery_holds(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> bool:
    return recovery_pending(store, slug, agent) and any(
        record["ended_at"] is None or now_ms - record["ended_at"] < RECOVERY_HOLD_MS
        for record in outage.read(slug).values()
    )


def recovery_blocker(store: RedisStore, slug: str, agent: AgentRecord) -> str:
    record = _recovery_record(store, slug, agent)
    return record.get("blocked") or f"{record['attempts']} of {RECOVERY_ATTEMPTS} resume attempts made"


def _recovery_current(store: RedisStore, slug: str, agent: AgentRecord, context: "RestoreContext") -> bool:
    rows = {task["id"]: task for task in pass_state(context.ledger, slug)["tasks"]}
    record = _recovery_record(store, slug, agent)
    if record.get("state") != "pending" or not _candidate(agent, rows):
        return False
    claims = fencing.read_claims(store, slug)
    return record["identity"] == _recovery_identity(agent, claims) and _recovery_owner(
        agent, rows, context.at, _pass_reads(store, slug, [agent], claims, [])
    )


def _recovery_text(slug, agent, task):
    folder = ledger_workspace.named(slug, agent, task.get("workspace"))
    return (
        f"Service is back after the outage. As {agent.name}, re-read your task folder {folder} "
        f"(steering.md, progress.md, proof.md), then run agentihooks msg inbox and continue your own task {agent.task}. "
        "Keep your existing claim; do not claim new work."
    )


def _hold_reason(owned: bool, live: bool, observed: Any) -> str:
    if not owned:
        return "its task ownership changed"
    if not live or (not observed.provider_error and observed.state == idle.WORKING):
        return ""
    if observed.typed or observed.prompt_title:
        return "its pane holds input"
    if observed.state not in {idle.IDLE, idle.WORKING} and not observed.provider_error:
        return f"its pane reads {observed.state}"
    return ""


def _pending_owners(
    store: RedisStore, slug: str, rows: dict[str, Any], now_ms: int
) -> tuple[PassReads, list[AgentRecord]]:
    """The pass reads and the listed agents whose pending recovery still matches their claim, ownership and exit."""
    agents = store.agents(slug)
    records = _pass_reads(store, slug, [], {}, agents).records
    retryable = [
        agent
        for agent in agents
        if records[agent.name].get("state") == "pending" and records[agent.name]["attempts"] < RECOVERY_ATTEMPTS
    ]
    if not retryable:
        return PassReads({}, {}, {}, records), []
    claims = fencing.read_claims(store, slug)
    due = [agent for agent in retryable if records[agent.name]["identity"] == _recovery_identity(agent, claims)]
    found = _pass_reads(store, slug, [agent for agent in due if _candidate(agent, rows)], claims, [])
    reads = replace(found, records=records)
    owners = [agent for agent in due if _recovery_owner(agent, rows, now_ms, reads)]
    exited = deliberate_exit.recorded_many(store, slug, [agent.name for agent in owners])
    return reads, [agent for agent in owners if agent.name not in exited]


def _pending_owner(store: RedisStore, slug: str, agent: AgentRecord, rows: dict[str, Any], now_ms: int) -> bool:
    """Whether ``agent`` still owns a pending recovery, read fresh for that agent alone."""
    if not recovery_pending(store, slug, agent) or not _candidate(agent, rows):
        return False
    return _recovery_owner(agent, rows, now_ms, _pass_reads(store, slug, [agent], fencing.read_claims(store, slug), []))


def recover_outages(
    slug: str, store: RedisStore, ledger: "Ledger", runtime: "Runtime", rows: dict, now_ms: int
) -> list[str]:
    if outage.open_records(slug):
        return []
    actions, live = [], runtime.live_names()
    context = RestoreContext(runtime, now_ms, ledger)
    key = store.key(slug, RECOVERY)
    reads, owners = _pending_owners(store, slug, rows, now_ms)
    current = {task["id"]: task for task in pass_state(ledger, slug)["tasks"]} if owners else {}
    for agent in owners:
        if actions and not _pending_owner(store, slug, agent, rows, now_ms):
            continue
        record = reads.records[agent.name]
        observed = runtime.observe(agent)
        if record["last_at"] == now_ms:
            continue
        owned = _recovery_owner(agent, current, now_ms, reads)
        if held := _hold_reason(owned, agent.name in live, observed):
            store.redis.hset(key, agent.name, json.dumps({**record, "blocked": held}))
            continue
        record.pop("blocked", None)
        if agent.name in live and not observed.provider_error and observed.state == idle.WORKING:
            record["state"] = "done"
        else:
            record["attempts"] += 1
            record["last_at"] = now_ms
            store.redis.hset(key, agent.name, json.dumps(record))
            text = _recovery_text(slug, agent, rows[agent.task])
            if agent.name in live:
                why = runtime.nudge(agent, text)
                if not why and not observed.provider_error:
                    record["state"] = "done"
            else:
                why = _recover_process(store, slug, agent, rows[agent.task], context, text)
                if not why:
                    record["state"] = "done"
            if record["state"] == "pending" and record["attempts"] >= RECOVERY_ATTEMPTS:
                record["state"] = "exhausted"
            actions.append(f"outage resume for {agent.name}" + (f" refused: {why}" if why else ""))
        store.redis.hset(key, agent.name, json.dumps(record))
    return actions


def _recover_process(store: Any, slug: str, agent: Any, task: Any, context: Any, text: str) -> str:
    from scripts.swarm import snapshot
    from scripts.swarm.tick import SpawnError

    worktree = snapshot.worktrees(store.config(slug).repo, [agent.name]).get(agent.name, "")
    why = blocker(agent, worktree)
    if not _recovery_current(store, slug, agent, context):
        return "task ownership changed"
    try:
        if not why:
            try:
                placed = context.runtime.resume(store.config(slug), agent, text)
            except SpawnError as error:
                if error.status != "unsupported":
                    raise
            else:
                spawn_counts.placed(
                    store,
                    slug,
                    replace(
                        agent,
                        pane_id=placed.pane_id,
                        launched_at=placed.launched_at or context.at,
                        idle_ticks=0,
                        account=placed.account or agent.account,
                        model=placed.model or agent.model,
                        effort=placed.effort or agent.effort,
                        model_source=placed.model_source or agent.model_source,
                        profile_decision={**agent.profile_decision, **placed.profile_decision},
                    ),
                    context.runtime,
                )
                return ""
        return _restart_from_handoff(store, slug, agent, task, context)
    except Exception as error:
        return str(error) or type(error).__name__


def _restart_from_handoff(store: Any, slug: str, agent: Any, task: Any, context: Any) -> str:
    from scripts.swarm.tick import SpawnError, placed_record, primed

    if not _recovery_current(store, slug, agent, context):
        return "task ownership changed"
    handoff = recovery_text(store, slug, agent.task)
    transfers.record(store, slug, agent, "outage", handoff, context.at)
    transfer = transfers.attach(store, slug, agent)
    task = primed(store, slug, agent.seat, {**task, "handoff": handoff, "transfer": transfer})
    if not _recovery_current(store, slug, agent, context):
        return "task ownership changed"
    config = store.config(slug)
    try:
        placed = context.runtime.spawn(config, agent.lane, agent.name, task)
    except SpawnError as error:
        if error.status != "unsupported":
            raise
        placed = context.runtime.spawn(config, agent.lane, agent.name, {**task, profile_choice.FRESH: True})
    spawn_counts.placed(
        store,
        slug,
        replace(
            placed_record(agent, placed),
            conversation_id=placed.conversation_id,
            launched_at=placed.launched_at or context.at,
            idle_ticks=0,
        ),
        context.runtime,
    )
    return ""


def recovery_text(store: RedisStore, slug: str, task: str) -> str:
    return store.handoff(slug, task) or transfers.last_handoff(store, slug, task)


def free_seat(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> dict:
    store.redis.hdel(store.key(slug, RECOVERY), agent.name)
    error = store.redis.get(store.key(slug, outage.PANE, agent.name))
    folder = ledger_workspace.folder(slug, agent.task)
    handoff = recovery_text(store, slug, agent.task) or STUCK_HANDOFF.format(
        task=agent.task, name=agent.name, error=error, folder=folder
    )
    return transfers.record(store, slug, agent, "outage", handoff, now_ms, agent.harness)
