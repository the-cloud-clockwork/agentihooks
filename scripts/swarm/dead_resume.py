from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from hooks.context import context_recycle, keep_going
from scripts.swarm import expert_launch, expert_lineage, outage, spawn_counts
from scripts.swarm.execution import relaunched_at
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore

if TYPE_CHECKING:
    from scripts.swarm.tick import Ledger, Placed, Runtime


def skip_binding(agent: AgentRecord, facts: dict, live: set[str]) -> bool:
    from scripts.hive import reports

    return agent.state != "retiring" and (
        agent.name not in facts
        or (
            facts[agent.name].get("process") is False
            and agent.name not in live
            and agent.runtime_backend == "local"
            and not reports.host(agent)
        )
    )


def _owns(store: RedisStore, slug: str, agent: AgentRecord, ledger: Any) -> bool:
    from scripts.swarm.tick import LEASE_MS

    if agent not in store.agents(slug):
        return False
    if agent.seat and store.seats.occupant(agent.seat).occupant != agent.name:
        return False
    if agent.lane in (MASTER, SLAVE):
        return True
    if agent.lane == expert_launch.LANE:
        return expert_lineage.goes_on(store, slug, agent)
    task = ledger.task(slug, agent.task) or {}
    return (
        task.get("state") in {"claimed", "pr"}
        and task.get("claimed_by") == agent.name
        and store.ensure_claim(slug, agent, LEASE_MS)
    )


RESUME_ATTEMPTS = 3
CAPPED_REASON = f"it ended again after each of its last {RESUME_ATTEMPTS} resumes"
UNCONFIRMED = "the handoff on its seat was never confirmed"
CAPPED_HANDOFF = """## Intent
Continue task {task}; {name} ended again after each of its last {attempts} resumes, so the swarm stopped resuming it.

## Done
unknown: {name} left no handoff document; its task folder records its steps and evidence.

## Stopped at
{name} ended again after its resume number {attempts}.

## Decisions and promises
unknown: none recorded outside the task folder and the ledger.

## Next
Read the task folder {folder} (steering.md, progress.md, proof.md) and the ledger task {task}, then continue the task.

## Read first
{folder}/progress.md

<!-- handoff complete -->
"""


def _resumes_key(store: RedisStore, slug: str, name: str) -> str:
    return store.key(slug, "dead-resumes", name)


def failed_resumes(store: RedisStore, slug: str, agent: AgentRecord) -> int:
    """Resumes in a row after which the agent ended again; a heartbeat one start grace after the last resets it."""
    from scripts.swarm import idle
    from scripts.swarm.tick import STARTUP_GRACE_MS

    raw = store.redis.get(_resumes_key(store, slug, agent.name))
    if not raw:
        return 0
    record: dict[str, int] = json.loads(raw)
    beat: dict[str, Any] | None = idle.heartbeat(store.redis, slug, agent.name)
    if beat and int(beat["at"]) > record["at"] + STARTUP_GRACE_MS:
        return 0
    return record["count"]


def note_resume(store: RedisStore, slug: str, agent: AgentRecord, at: int) -> None:
    """Counts a reaper resume toward the cap, unless an open outage or a provider error on its pane holds the agent."""
    from scripts.swarm import idle

    if outage.held(store, slug, agent.name):
        return
    count = failed_resumes(store, slug, agent) + 1
    store.redis.set(_resumes_key(store, slug, agent.name), json.dumps({"count": count, "at": at}), ex=idle.BEAT_TTL_S)


def _hand_off_capped(store: RedisStore, slug: str, agent: AgentRecord, at: int) -> None:
    """Leave the task a handoff that says its agent kept ending. An expert gets none here: the expert seats pass
    writes the recovery handoff of its seat, in the expert handoff form."""
    if agent.lane == expert_launch.LANE:
        return
    from scripts.handoff import envelope, transfers
    from scripts.swarm_ledger.ledger_workspace import folder

    text = CAPPED_HANDOFF.format(
        task=agent.task, name=agent.name, attempts=RESUME_ATTEMPTS, folder=folder(slug, agent.task)
    )
    built = envelope.build(store, slug, agent, "exit", None, at)
    store.put_handoff(slug, agent.task, text, seat=agent.seat, envelope=built)
    transfers.record(store, slug, agent, "exit", text, at)


def _handed(store: RedisStore, slug: str, agent: AgentRecord) -> str:
    """Why the handoff stored for an agent's task sends it to a fresh agent. An expert's handoff leaves its seat once
    the expert confirms it, so one another agent wrote was never confirmed."""
    envelope: dict[str, Any] = store.handoff_envelope(slug, agent.task) or {}  # pyright: ignore[reportUnknownMemberType]
    if agent.lane == expert_launch.LANE and envelope.get("agent") != agent.name:
        return UNCONFIRMED
    return "a handoff was submitted"


def _reason(store: RedisStore, slug: str, agent: AgentRecord) -> str:
    if store.handoff(slug, agent.task):
        return _handed(store, slug, agent)
    if not agent.conversation_id:
        return "resume failed because no conversation id was recorded"
    used = context_recycle._used(agent.conversation_id)
    limit = store.config(slug).compact_limit or context_recycle.COMPACT_LIMIT
    if used is not None and used >= limit * 1000 and not keep_going.held(agent.conversation_id):
        return "the conversation reached its compact limit"
    if agent.lane != MASTER and failed_resumes(store, slug, agent) >= RESUME_ATTEMPTS:
        return CAPPED_REASON
    return ""


def resumable(store: RedisStore, slug: str, agent: AgentRecord, ledger: Any) -> bool:
    """Whether a dead agent may reopen its own conversation: no handoff or compact limit sends its task to a fresh
    agent, and it still holds its record, seat, task row and claim."""
    return not _reason(store, slug, agent) and _owns(store, slug, agent, ledger)


FRESH_NOTICE = "Starting a fresh agent after {name} ended because {reason}."
RESUME_TEXT = (
    "Your pane ended unexpectedly. Continue your task in this conversation and seat. "
    "Read your task progress and proof and handle your inbox before continuing."
)


def relaunched(agent: AgentRecord, placed: Placed, at: int) -> AgentRecord:
    """The record of ``agent`` once its conversation reopened as ``placed``, launched ``at`` when that names no time."""
    return replace(
        agent,
        pane_id=placed.pane_id,
        launched_at=relaunched_at(agent, placed.launched_at or at),
        idle_ticks=0,
        account=placed.account or agent.account,
        model=placed.model or agent.model,
        effort=placed.effort or agent.effort,
        model_source=placed.model_source or agent.model_source,
        profile=placed.profile or agent.profile,
        route_kind=placed.route_kind,
        remote_control=placed.remote_control,
        desired_route_kind=agent.desired_route_kind if placed.desired_route_kind is None else placed.desired_route_kind,
        profile_decision={**agent.profile_decision, **placed.profile_decision},
        launch_timings=placed.launch_timings,
    )


def reopen(
    slug: str,
    store: RedisStore,
    ledger: Ledger,
    runtime: Runtime,
    agent: AgentRecord,
    at: int,
    notice: str = FRESH_NOTICE,
) -> bool:
    config = store.config(slug)
    if config.state in {"stopped", "stopping"} or not _owns(store, slug, agent, ledger):
        return False
    reason = _reason(store, slug, agent)
    if not reason:
        try:
            placed = runtime.resume(
                config,
                expert_lineage.resumed(store, slug, agent),
                RESUME_TEXT,
            )
        except Exception as error:
            reason = f"resume failed: {error}"
        else:
            if not _owns(store, slug, agent, ledger):
                runtime.retire(replace(agent, pane_id=placed.pane_id))
                return False
            spawn_counts.placed(
                store,
                slug,
                relaunched(agent, placed, at),
                runtime,
                placed,
            )
            store.names.note(agent.name, session_id=agent.conversation_id)
            ledger.notify(slug, f"Resumed {agent.name} in its own conversation and seat after its pane ended.")
            return True
    if reason == CAPPED_REASON:
        _hand_off_capped(store, slug, agent, at)
    if notice:
        ledger.notify(slug, notice.format(name=agent.name, reason=reason))
    return False
