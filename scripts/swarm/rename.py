import json
from dataclasses import replace
from typing import Any, cast

from scripts.swarm import commands, controller, lease, live_binding, naming, restore_parts
from scripts.swarm.runtime import herdr_target
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmError

LOCK_MS = 600_000
CONNECT_S = 5.0


def rename_swarm(store: Any, slug: str, ledger: Any, runtime: Any, at: int) -> list[str]:
    held = lease.acquire(store, slug, commands.hive_id())
    if held is None:
        raise SwarmError(f"swarm {slug}: belongs to another hive")
    token = controller.take_tick_lock(store, slug, held, LOCK_MS, "rename")
    if token is None:
        raise SwarmError(restore_parts.refusal(store, slug) or f"swarm {slug}: another tick or rename is running")

    def keep():
        controller.keep_tick(store, slug, held, token, LOCK_MS, "rename")

    try:
        config = store.ensure_code(slug)
        panes = {p["pane_id"]: p for p in runtime.herdr(["agent", "list"])["agents"]}
        actions, workspaces = [], set()
        for agent in store.agents(slug):
            pane = panes.get(agent.pane_id)
            if pane is None:
                raise SwarmError(f"no live pane for {agent.name}; run the swarm tick first")
            reserved = store.redis.get(store.key(slug, "rename-to", agent.name)) or ""
            _check_pane(store.names, agent, pane, reserved)
            keep()
            new = _new_name(store, slug, agent, at)
            if pane.get("name") != herdr_target(new):
                keep()
                runtime.herdr(["agent", "rename", agent.pane_id, herdr_target(new)])
                actions.append(f"renamed {agent.name} to {new}")
            if agent.harness == "codex":
                keep()
                _name_codex(store, slug, runtime, agent, new)
            keep()
            store.names.alias(agent.name, new)
            _move_agent(store, slug, agent, new, at)
            for old in store.names.aliases(new):
                keep()
                ledger.rename_agent(slug, old, new)
            workspaces.add(pane["workspace_id"])
        label = naming.space(config.repo, config.code, config.slug)
        for workspace in runtime.herdr(["workspace", "list"])["workspaces"]:
            if workspace["workspace_id"] not in workspaces and workspace.get("label") != f"swarm-{slug}":
                continue
            if workspace.get("label") != label:
                keep()
                runtime.herdr(["workspace", "rename", workspace["workspace_id"], label])
                actions.append(f"renamed space {workspace['workspace_id']} to {label}")
        return actions
    finally:
        controller.release_tick_lock(store, slug, token, "rename")


def _name_codex(store: RedisStore, slug: str, runtime: Any, agent: AgentRecord, new: str) -> None:
    """Name a Codex agent's conversation: its app server thread when managed, else its pane session."""
    if live_binding.managed(agent):
        _name_thread(store, slug, agent, new)
    else:
        _name_session(store, slug, runtime, agent.pane_id, new)


def _name_session(store, slug, runtime, pane_id, new):
    key = store.key(slug, "session-name", pane_id)
    if store.redis.get(key) != new:
        runtime.herdr(["pane", "run", pane_id, f"/rename {new}"])
        store.redis.set(key, new)


def _name_thread(store: RedisStore, slug: str, agent: AgentRecord, new: str) -> None:
    """Name a managed Codex agent's app server thread with the title launch gives it; a refusal retries next rename."""
    from scripts.codex_session import protocol, supervisor

    record = live_binding.transport(store, agent)
    if record is None or not record.thread_id:
        return
    name = supervisor.thread_title(slug, replace(agent, name=new))
    key = store.key(slug, "session-name", agent.pane_id)
    redis = cast(Any, store).redis
    if redis.get(key) == name:
        return
    try:
        connection = protocol.connect(record.endpoint_ref.removeprefix(supervisor.UNIX), CONNECT_S)[0]
        try:
            protocol.set_thread_name(connection, record.thread_id, name)
        finally:
            connection.close()
    except protocol.Refused:
        return
    except (OSError, TimeoutError, protocol.ProtocolError) as exc:
        raise SwarmError(f"cannot name the thread of {agent.name}: {exc}") from exc
    redis.set(key, name)


def _check_pane(names, agent, pane, reserved=""):
    from scripts.herdr_host import agent_name

    known = tuple(filter(None, (agent.name, names.resolve(agent.name), reserved, *names.aliases(agent.name))))
    accepted = {value for name in known for value in (name, name[:32], agent_name(name))}
    session = pane.get("agent_session") or {}
    if pane.get("name") not in accepted or (
        session.get("value") and agent.conversation_id and session["value"] != agent.conversation_id
    ):
        raise SwarmError(f"pane {agent.pane_id} belongs to another agent")


def _new_name(store, slug, agent, at):
    new = store.names.resolve(agent.name)
    if naming.parse(new):
        return new
    key = store.key(slug, "rename-to", agent.name)
    if reserved := store.redis.get(key):
        return reserved
    new = store.next_name(slug, agent.lane, at=agent.started_at or at)
    store.redis.set(key, new)
    store.names.note(new, session_id=agent.conversation_id)
    return new


def _move_agent(store: RedisStore, slug: str, agent: AgentRecord, new: str, at: int) -> None:
    if agent.name != new:
        key = store.key(slug, "agents")
        claim = store.key(slug, "claim", agent.task)
        with store.redis.pipeline() as pipe:
            pipe.hset(key, new, json.dumps(replace(agent, name=new).row()))
            pipe.hdel(key, agent.name)
            if agent.task != MASTER and store.claimant(slug, agent.task) == agent.name:
                pipe.set(claim, new, keepttl=True)
            pipe.execute()
    if agent.seat:
        occupant = store.seats.occupant(agent.seat).occupant
        if occupant != new and store.names.resolve(occupant) == new:
            store.seats.occupy(agent.seat, new, at)
    for old in store.names.aliases(new):
        for kind in ("heartbeat", "wait", "waited"):
            key = store.key(slug, kind, old)
            if store.redis.exists(key):
                store.redis.renamenx(key, store.key(slug, kind, new))
                store.redis.delete(key)
