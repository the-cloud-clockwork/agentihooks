from __future__ import annotations

import json
import sys
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from scripts.handoff import transfers
from scripts.swarm import master_alarm, reaper
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_v2 import masters as master_seats

if TYPE_CHECKING:
    from scripts.swarm.tick import Ledger, Runtime

DEADLINE_MS = 2 * 60 * 1000
RETRY_MS = 5 * 60 * 1000
NO_HOOK = "master {name} reported no hook within two minutes of its launch"


def read(store: RedisStore, slug: str) -> dict:
    raw = store.redis.get(store.key(slug, "master-start"))
    return json.loads(raw) if raw else {}


def save(store: RedisStore, slug: str, pending: dict) -> None:
    store.redis.set(store.key(slug, "master-start"), json.dumps(pending))


def clear_unalerted(store: RedisStore, slug: str) -> None:
    if not read(store, slug).get("alerted"):
        store.redis.delete(store.key(slug, "master-start"))


def begin(store: RedisStore, slug: str, name: str, task: dict, at: int) -> None:
    pending = read(store, slug)
    state = {"name": name, "task": task, "attempt": pending.get("attempt", 0) + 1, "at": at}
    if pending.get("alerted"):
        state["alerted"] = True
    save(store, slug, state)


def withdraw(store: RedisStore, slug: str, pending: dict) -> None:
    if pending:
        save(store, slug, pending)
    else:
        store.redis.delete(store.key(slug, "master-start"))


def blocked(pending: dict, at: int) -> bool:
    if pending.get("alerted"):
        return at - pending["at"] < RETRY_MS
    return bool(pending.get("name"))


def deadline_ms(agent: AgentRecord) -> int:
    """A deferred launch returns before its login, so its hook may come as late as the launch budget it carries."""
    return max(DEADLINE_MS, agent.profile_decision.get("validation", {}).get("deadline_ms", DEADLINE_MS))


def wrote_ledger(agent: AgentRecord, doc: dict[str, Any]) -> bool:
    """The agent wrote a ledger event at or after its launch."""
    since = agent.launched_at or agent.started_at
    meta: dict[str, Any] = doc.get("_meta", {})
    events: list[dict[str, Any]] = meta.get("events", [])
    return any(event.get("by") == agent.name and event.get("at", 0) >= since for event in events)


def seated(agent: AgentRecord, live: set[str], doc: dict[str, Any]) -> bool:
    """A live master holds its seat once working, or while starting once it has written the ledger since launch,
    because a lost hook report leaves a live master in starting."""
    if agent.name not in live:
        return False
    return agent.state == "working" or (agent.state == "starting" and wrote_ledger(agent, doc))


def dead(agent: AgentRecord, live: set[str], at: int) -> bool:
    """A starting master with no live process past its start deadline will never report."""
    since = agent.launched_at or agent.started_at
    return agent.state == "starting" and agent.name not in live and at - since >= deadline_ms(agent)


def killed(store: RedisStore, agent: AgentRecord, live: set[str], at: int) -> bool:
    """A working master past its start deadline whose session ended without leaving its seat: missing from ``live`` on
    this host, or left out by a report its own hive wrote after that deadline, which also decides where one hive runs
    as several pods. A hive that cannot be read tells nothing."""
    from scripts.hive import pod_identity, reports

    launched = max(agent.started_at, agent.launched_at)
    due = launched + deadline_ms(agent)
    if agent.state != "working" or not launched or agent.name in live or at < due:
        return False
    if reports.workspace_host(agent) or pod_identity.enabled():
        return reports.Reports(store.redis).leaves_out(agent, due)
    return True


def hooked(store: RedisStore, slug: str, agent: AgentRecord) -> bool:
    """The master's own hooks beat since its launch, which proves a live session where no hive report reaches."""
    from scripts.swarm import idle

    read = idle.heartbeat  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    beat: dict[str, int] | None = read(store.redis, slug, agent.name)  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
    return beat is not None and beat["at"] >= (agent.launched_at or agent.started_at)


def beat_at(store: RedisStore, slug: str, agent: AgentRecord) -> int:
    """When the master's own hooks last beat, 0 for never, read from the hive its record names and from the root, so a
    reader on another hive sees it too."""
    from scripts.hive import scope
    from scripts.swarm import idle

    keys = [idle.key(slug, "heartbeat", agent.name, f"{scope.root(hive)}:swarm") for hive in {"", agent.hive}]
    raws: list[str | None] = store.redis.mget(keys)
    return max((json.loads(raw)["at"] for raw in raws if raw), default=0)


def unfinished(slug: str, agent: AgentRecord) -> bool:
    """A front door master whose record holds no execution: a hand start wrote nothing more, and ``master up`` through
    herdr wrote a pane and a launch time."""
    return (
        bool(agent.seat)
        and master_seats.is_lead(slug, agent)  # pyright: ignore[reportUnknownMemberType]
        and agent.state in ("starting", "working")
        and not agent.execution_id
    )


def complete(store: RedisStore, slug: str, agents: list[AgentRecord], runtime: Any, hive: str) -> bool:
    """Finish the record of a live front door master that runs on this host, whoever started it; True once written.

    Only the host of a session sees its process and pane, and a record that names a hive needs an execution, so the
    master's own hive binds it. A launch that holds the master launch lock still writes its own record."""
    from scripts.swarm import master_lock

    agent = next((a for a in agents if unfinished(slug, a)), None)
    if agent is None or store.redis.get(master_lock.key(store, slug)):
        return False
    try:
        return _bind(store, slug, agent, runtime, hive)
    except SwarmError as refused:
        print(f"could not complete the record of {agent.name}: {refused}", file=sys.stderr)
        return False


def _bind(store: RedisStore, slug: str, agent: AgentRecord, runtime: Any, hive: str) -> bool:
    from scripts import terminate_agent
    from scripts.swarm import live_binding, take_master

    session = live_binding.bound_session(agent, terminate_agent.sessions())
    if session is None or not session.session_id or session.status != "alive" or not hooked(store, slug, agent):
        return False
    if store.seats.occupant(agent.seat).occupant != agent.name:  # pyright: ignore[reportUnknownMemberType]
        return False
    panes: dict[str, str] = runtime.conversations() or {}
    pane = (
        next((p for p, held in panes.items() if held == session.session_id), "") or runtime.recover(agent.name).pane_id
    )
    pid = session.process.pid
    facts = live_binding.read(agent, pid)
    if not pane or not facts.get("harness") or agent not in store.agents(slug):  # pyright: ignore[reportUnknownMemberType]
        return False
    found = replace(
        live_binding.fill(replace(agent, harness=""), facts),
        state="working",
        pane_id=pane,
        conversation_id=session.session_id,
        launched_at=agent.launched_at or agent.started_at,
        route_kind=take_master.pid_route(pid, take_master.PROC),
    )
    take_master.placed(store, slug, found, hive, pid)  # pyright: ignore[reportUnknownMemberType]
    return True


def failed(store: RedisStore, slug: str, error: str, at: int) -> list[str]:
    pending = read(store, slug)
    repeated = pending.get("alerted") and master_alarm.read(store, slug).get("error") == error
    master_alarm.failed(store, slug, error, at)
    if pending.get("attempt") == 1:
        save(store, slug, {**pending, "name": "", "retry": True})
    return [] if repeated else [error]


def observe(slug: str, config: SwarmConfig, store: RedisStore, ledger: Ledger, runtime: Runtime, at: int) -> list[str]:
    pending = read(store, slug)
    if not pending:
        return []
    if config.state == "stopping":
        store.redis.delete(store.key(slug, "master-start"))
        return []
    records = [a for a in store.agents(slug) if master_seats.is_lead(slug, a)]
    masters = [a for a in records if a.state != "finished"]
    agent = next((a for a in masters if a.name == pending["name"]), None)
    if any(a.name != pending["name"] for a in masters) or any(
        a.name == pending["name"] and a.state == "finished" for a in records
    ):
        store.redis.delete(store.key(slug, "master-start"))
        return []
    if agent and (runtime.reported(agent) or hooked(store, slug, agent)):
        store.put_agent(slug, replace(agent, state="working"))
        store.clear_handoff(slug, MASTER)
        store.redis.delete(store.key(slug, "master-start"))
        return []
    if (pending.get("alerted") and not agent) or at - pending["at"] < (deadline_ms(agent) if agent else DEADLINE_MS):
        return []
    if agent:
        master_alarm.failed(store, slug, NO_HOOK.format(name=agent.name), at)
    if agent and not runtime.retire(agent, homes=reaper.scratch_homes(slug, agent.task)):
        if not pending.get("retire_told"):
            save(store, slug, {**pending, "retire_told": True})
            ledger.notify(
                slug, "The master reported no hook and its launch could not be retired. Operator action is required."
            )
        return [f"could not retire unreported master {agent.name}, retrying next tick"]
    if agent:
        transfers.failed(store, slug, agent)
        store.drop_agent(slug, agent.name)
    if pending.get("alerted"):
        save(store, slug, {**pending, "at": at})
        return []
    if pending["attempt"] == 1 and not pending.get("retry"):
        save(store, slug, {**pending, "name": "", "retry": True, "at": at})
        return [f"lost {agent.name}"] if agent else ["master launch failed, retrying once"]
    save(store, slug, {**pending, "alerted": True, "at": at})
    ledger.notify(
        slug,
        "The master reported no hook within two minutes on either launch. The operator has been alerted; automatic retries continue every five minutes. The original handoff is retained.",
    )
    return ["master startup failed twice, raised to the operator"]
