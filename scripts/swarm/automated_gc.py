import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from scripts.inbox import store as inbox_store
from scripts.inbox.relay import RELAYED
from scripts.swarm import idle, launch_check, outage

if TYPE_CHECKING:
    from scripts.swarm.store import AgentRecord, RedisStore
    from scripts.tick.steps.claims import Runtime

LIMIT_MS = 30 * 60 * 1000
IDLE_ANSWER = "nothing to do"
REPLY_PREFIX = "done: replied with message "
TEXT = (
    "You are an automated ledger agent and have been inactive for thirty minutes. "
    'What are you doing? Reply to this message with exactly "nothing to do" if you have no work, '
    "otherwise describe your work. Three nothing to do answers end your agent and close its pane."
)


def owned(slug: str, agent) -> bool:
    return bool(agent.seat) and agent.profile_decision.get("automated") == {"swarm": slug, "seat": agent.seat}


def _key(store, slug, agent):
    return store.key(slug, "automated-gc", agent.execution_id or f"{agent.name}:{agent.started_at}")


def state(store: "RedisStore", slug: str, agent: "AgentRecord") -> dict[str, Any]:
    return _record(store.redis.get(_key(store, slug, agent)))


def _record(raw: str | None) -> dict[str, Any]:
    return json.loads(raw) if raw else {"idle_answers": 0, "answers": [], "request": "", "last_probe": 0}


def states(store: "RedisStore", slug: str, agents: list["AgentRecord"]) -> list[dict[str, Any]]:
    """``state`` of each of agents, read in one call."""
    return [_record(raw) for raw in store.redis.mget([_key(store, slug, agent) for agent in agents])]


def _save(store, slug, agent, record):
    store.redis.set(_key(store, slug, agent), json.dumps(record))


_ITEM_FIELDS = ("id", "sender", "text", "state", "reason", "ref")


def _lean(row: list[str | None]) -> inbox_store.Item:
    id_, sender, text, item_state, reason, ref = (value or "" for value in row)
    return inbox_store.Item(
        id=id_,
        sender=sender,
        address="",
        text=text,
        state=item_state,
        created_at=0,
        updated_at=0,
        reason=reason,
        ref=ref,
    )


def _held(
    inbox: inbox_store.InboxStore, worlds: list[inbox_store.InboxStore], item_ids: list[str]
) -> dict[str, tuple[inbox_store.InboxStore, inbox_store.Item | None]]:
    """Each id with the first world holding its receiving copy, read in one call per world;
    an id no world holds is looked up with ``find``, which logs it as gone."""
    found: dict[str, tuple[inbox_store.InboxStore, inbox_store.Item | None]] = {}
    left = list(dict.fromkeys(item_ids))
    for world in worlds:
        if not left:
            break
        with world.redis.pipeline(transaction=False) as pipe:
            for item_id in left:
                pipe.hmget(world.key("item", item_id), *_ITEM_FIELDS)
            rows = pipe.execute()
        found |= {
            item_id: (world, _lean(row))
            for item_id, row in zip(left, rows, strict=True)
            if row[0] is not None and row[4] != RELAYED
        }
        left = [item_id for item_id in left if item_id not in found]
    return found | {item_id: (inbox, inbox.find(item_id, "automated-gc")) for item_id in left}


def _questions(
    inbox: inbox_store.InboxStore, records: list[dict[str, Any]]
) -> dict[str, tuple[inbox_store.InboxStore, inbox_store.Item | None]]:
    """The open activity questions of records and the answers they name, read per inbox world."""
    requests = [record["request"] for record in records if record["request"]]
    if not requests:
        return {}
    worlds = inbox.worlds()
    found = _held(inbox, worlds, requests)
    answers = [
        item.reason.removeprefix(REPLY_PREFIX)
        for _, item in found.values()
        if item is not None and item.reason.startswith(REPLY_PREFIX)
    ]
    return found | _held(inbox, worlds, answers)


def _answer(
    inbox: inbox_store.InboxStore,
    agent: "AgentRecord",
    record: dict[str, Any],
    now_ms: int,
    found: dict[str, tuple[inbox_store.InboxStore, inbox_store.Item | None]] | None = None,
) -> bool:
    found = _questions(inbox, [record]) if found is None else found
    _, request = found[record["request"]]
    if request is None:
        record["request"] = ""
        return False
    if not request.reason.startswith(REPLY_PREFIX):
        if request.state in inbox_store.CLOSED:
            record["request"] = ""
        return False
    world, answer = found[request.reason.removeprefix(REPLY_PREFIX)]
    if answer is None:
        record["request"] = ""
        return False
    if answer.ref != request.id or not inbox.acts_for(answer.sender, agent.name):
        return False
    record["answers"].append({"id": answer.id, "text": answer.text, "at": now_ms})
    record["answers"] = record["answers"][-3:]
    record["idle_answers"] = record["idle_answers"] + 1 if answer.text == IDLE_ANSWER else 0
    record["request"] = ""
    world.settle(answer.id, "swarm", "done", "activity answer recorded")
    return True


def _holds(store: "RedisStore", slug: str, names: list[str]) -> dict[str, str]:
    """``outage.held`` of each of names, with the open outages read once and the panes in one call."""
    evidence = "; ".join(line for record in outage.open_records(slug) for line in record["evidence"])
    panes = store.redis.mget([store.key(slug, outage.PANE, name) for name in names])
    return {name: evidence or pane or "" for name, pane in zip(names, panes, strict=True)}


def _ready(
    runtime: "Runtime",
    agent: "AgentRecord",
    hold: str,
    beat: dict[str, Any] | None,
    wait: dict[str, Any] | None,
    now_ms: int,
) -> Any:
    """The pane observation of agent when it counts idle, else None."""
    if hold:
        return None
    observed = runtime.observe(agent)
    if observed.typed or observed.prompt_title or observed.provider_error:
        return None
    return observed if idle.verdict(observed.state, beat, wait, now_ms) == idle.IDLE else None


def _still_idle(store: "RedisStore", slug: str, agent: "AgentRecord", observed: Any, now_ms: int) -> bool:
    """Whether agent, read alone again, still counts idle with the pane it showed."""
    if outage.held(store, slug, agent.name):
        return False
    beats, waits = (read(store.redis, slug, [agent.name]) for read in (idle.heartbeats, idle.waits))
    return idle.verdict(observed.state, beats[agent.name], waits[agent.name], now_ms) == idle.IDLE


def _deliver(inbox, runtime, agent, record):
    from scripts.inbox.dispatch import Dispatcher
    from scripts.swarm import capabilities

    if capabilities.of_agent(agent).push_inbox or Dispatcher(inbox).owner(agent.name):
        return True
    return (
        runtime.nudge(
            agent,
            f"Read activity question {record['request']} with agentihooks msg read, then answer it with "
            "agentihooks msg reply. Reply exactly nothing to do only when you have no work.",
        )
        is None
    )


def _due(
    agent: "AgentRecord", record: dict[str, Any], beat: dict[str, Any] | None, prompt: int | None, now_ms: int
) -> bool:
    active = max(agent.started_at, (beat or {}).get("at", 0), prompt or 0)
    return now_ms - max(active, record["last_probe"]) >= LIMIT_MS


def _probe(
    inbox: inbox_store.InboxStore,
    store: "RedisStore",
    slug: str,
    runtime: "Runtime",
    agent: "AgentRecord",
    record: dict[str, Any],
    now_ms: int,
) -> list[str]:
    if not record["request"]:
        item = inbox.send("swarm", agent.name, TEXT, ref=f"automated-activity:{now_ms}", task=agent.task)
        record.update(request=item.id, last_probe=now_ms, delivered=False)
        _save(store, slug, agent, record)
    if _deliver(inbox, runtime, agent, record):
        record["delivered"] = True
        _save(store, slug, agent, record)
    return [f"asked automated agent {agent.name} what it is doing"]


def run(
    slug: str,
    store: "RedisStore",
    ledger: Any,
    runtime: "Runtime",
    now_ms: int,
    release: Callable[["AgentRecord"], Any] | None = None,
) -> list[str]:
    inbox, actions = inbox_store.InboxStore(store.redis), launch_check.cleanup(store, slug, now_ms)
    agents = [agent for agent in store.agents(slug) if owned(slug, agent)]
    if not agents:
        return actions
    names = [agent.name for agent in agents]
    records, holds = states(store, slug, agents), _holds(store, slug, names)
    beats, waits = idle.heartbeats(store.redis, slug, names), idle.waits(store.redis, slug, names)
    prompts, found = idle.last_prompts(store.redis, slug, names), _questions(inbox, records)
    for agent, record in zip(agents, records, strict=True):
        if record["request"] and _answer(inbox, agent, record, now_ms, found):
            _save(store, slug, agent, record)
            actions.append(f"recorded activity answer from {agent.name}")
        observed = _ready(runtime, agent, holds[agent.name], beats[agent.name], waits[agent.name], now_ms)
        if observed is None:
            continue
        if record["idle_answers"] >= 3:
            if _still_idle(store, slug, agent, observed, now_ms) and runtime.retire(agent):
                ledger.notify(slug, "An automated agent ended after three nothing to do answers.")
                if release is None:
                    store.release(slug, agent.task, agent.name)
                    store.drop_agent(slug, agent.name)
                else:
                    release(agent)
                actions.append(f"collected automated agent {agent.name} after three idle answers")
            continue
        asks = (
            not record.get("delivered")
            if record["request"]
            else _due(agent, record, beats[agent.name], prompts[agent.name], now_ms)
        )
        if asks and _still_idle(store, slug, agent, observed, now_ms):
            actions += _probe(inbox, store, slug, runtime, agent, record, now_ms)
    return actions
