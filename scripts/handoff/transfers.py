import json
import shlex
import time
from typing import Any
from uuid import uuid4

from scripts.swarm import hash_pages
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError

LAUNCH_FAILED = "Launch failed"
PRUNE_AFTER_MS = 7 * 24 * 60 * 60 * 1000
PRUNE_BATCH = 500
ENDED = ("live", "absent")


def now_ms() -> int:
    return int(time.time() * 1000)


def first_next(text: str) -> str:
    from scripts.handoff.check import section

    return next((line.strip().lstrip("- ") for line in section(text, "Next").splitlines() if line.strip()), "")


def record(store, slug: str, agent, reason: str, text: str, at: int, avoid_harness: str = "") -> dict:
    row = {
        "id": uuid4().hex,
        "reason": reason,
        "seat": agent.seat,
        "task": agent.task,
        "predecessor": agent.name,
        "successor": "",
        "at": at,
        "handoff": text,
        "next": first_next(text),
        "continuity": {"state": "pending"} if text else {"state": "unknown", "gap": "No handoff document"},
        "binding": {"state": "pending"},
    }
    if avoid_harness:
        row["avoid_harness"] = avoid_harness
    store.redis.hset(store.key(slug, "transfers"), row["id"], json.dumps(row))
    return row


def list_transfers(store, slug: str) -> list[dict]:
    rows = [json.loads(v) for v in store.redis.hgetall(store.key(slug, "transfers")).values()]
    return sorted(rows, key=lambda row: (row["at"], row["id"]))


def scan_transfers(store: RedisStore, slug: str) -> list[dict[str, Any]]:
    """Every transfer row in time then id order, read in counted hash scan pages for per pass tick code."""
    rows = [json.loads(v) for v in hash_pages.fields(store.redis, store.key(slug, "transfers")).values()]
    return sorted(rows, key=lambda row: (row["at"], row["id"]))


def last_handoff(store, slug: str, task: str) -> str:
    return next((r["handoff"] for r in reversed(list_transfers(store, slug)) if r["task"] == task and r["handoff"]), "")


def latest_for_seat(store: RedisStore, slug: str, task: str, seat: str) -> dict[str, Any] | None:
    rows: list[dict[str, Any]] = list_transfers(store, slug)
    return next((row for row in reversed(rows) if row["task"] == task and row["seat"] == seat), None)


def get(store, slug: str, transfer: str) -> dict:
    raw = store.redis.hget(store.key(slug, "transfers"), transfer)
    if not raw:
        raise SwarmError("No such handoff transfer")
    return json.loads(raw)


def _change(store, slug, transfer, change, seat=""):
    from redis.exceptions import WatchError

    key = store.key(slug, "transfers")
    with store.redis.pipeline() as pipe:
        try:
            pipe.watch(key)
            if seat:
                pipe.watch(store.seats.key(seat))
            row = get(store, slug, transfer)
            change(row)
            pipe.multi()
            pipe.hset(key, transfer, json.dumps(row))
            pipe.execute()
            return row
        except WatchError as exc:
            raise SwarmError("The transfer changed; retry the command") from exc


def attach(store: RedisStore, slug: str, agent: AgentRecord, seat: str = "") -> dict[str, Any] | None:
    rows: list[dict[str, Any]]
    if seat:
        current = latest_for_seat(store, slug, agent.task, seat)
        rows = [current] if current and not current["successor"] else []
    else:
        rows = [r for r in list_transfers(store, slug) if r["task"] == agent.task and not r["successor"]]
    if not rows:
        return None
    occupancy = store.seats.occupant(agent.seat)

    def change(row: dict[str, Any]) -> None:
        row.update(successor=agent.name, seat=agent.seat, generation=occupancy.generation, attached_at=now_ms())

    return _change(store, slug, rows[-1]["id"], change)


def fresh(store, slug: str, transfer: str, at: int) -> dict:
    def change(row):
        row.update(successor="", decision={"choice": "fresh", "at": at})
        row["binding"] = {"state": "pending"}

    return _change(store, slug, transfer, change)


def failed(store: RedisStore, slug: str, agent: AgentRecord, reason: str = LAUNCH_FAILED) -> None:
    for row in list_transfers(store, slug):
        if row["successor"] != agent.name or row["binding"]["state"] == "live":
            continue
        at = now_ms()

        def change(current: dict[str, Any], at: int = at) -> None:
            current["binding"] = {"state": "absent", "at": at, "session": agent.name, "reason": reason}

        _change(store, slug, row["id"], change)
        retry = {
            **row,
            "id": uuid4().hex,
            "at": max(at, row["at"] + 1),
            "successor": "",
            "continuity": {"state": "pending"} if row["handoff"] else row["continuity"],
            "binding": {"state": "pending"},
            "retry_of": row["id"],
        }
        store.redis.hset(store.key(slug, "transfers"), retry["id"], json.dumps(retry))


def detach(store, slug: str, agent) -> None:
    """A spawn that waits on capacity hands its transfer back to the next spawn, recording no failed binding."""
    for row in list_transfers(store, slug):
        if row["successor"] != agent.name or row["binding"]["state"] == "live":
            continue

        def change(current):
            current["successor"] = ""

        _change(store, slug, row["id"], change)


def observe(store: RedisStore, slug: str, live: set[str]) -> None:
    agents = {agent.name: agent for agent in store.agents(slug)}
    held = _held(store, slug, agents)
    found = _hive_reports(store, [agent for row in held if (agent := agents.get(row["successor"])) is not None])
    for row in held:
        agent = agents.get(row["successor"])
        hosted = agent is not None and _hosted(found[agent.name], agent)
        state = "live" if row["successor"] in live or hosted else "absent"
        if not _bound(row, state):
            _bind(store, slug, row, state)


def _held(store: RedisStore, slug: str, agents: dict[str, AgentRecord]) -> list[dict[str, Any]]:
    """The transfer rows a pass judges: a launched successor with no live binding that still holds its seat at the
    generation it attached at; every candidate seat is read in one pipelined round trip."""
    unlaunched = {name for name, agent in agents.items() if agent.state in ("starting", "launching")}
    rows = [
        row
        for row in scan_transfers(store, slug)
        if row["successor"] and row["binding"]["state"] != "live" and row["successor"] not in unlaunched
    ]
    seats = store.seats.occupants(row["seat"] for row in rows)
    return [
        row
        for row in rows
        if seats[row["seat"]].occupant == row["successor"] and seats[row["seat"]].generation == row["generation"]
    ]


def _hive_reports(store: RedisStore, agents: list[AgentRecord]) -> dict[str, dict[str, Any] | None]:
    """Each successor's hive execution report by its name, every distinct report read in one pipelined round trip."""
    from scripts.hive import reports

    keys = {agent.name: reports.key(reports.host(agent)) for agent in agents}
    wanted = sorted(set(keys.values()))
    with store.redis.pipeline() as pipe:
        for key in wanted:
            pipe.get(key)
        replies = iter(pipe.execute())
    raw = {key: next(replies) for key in wanted}
    return {name: json.loads(raw[key]) if raw[key] else None for name, key in keys.items()}


def _hosted(report: dict[str, Any] | None, agent: AgentRecord) -> bool:
    """True when the successor's hive report lists its execution at its generation and its name as live there."""
    return (
        report is not None
        and report["executions"].get(agent.execution_id, {}).get("generation") == agent.generation
        and agent.name in report["names"]
    )


def _bound(row: dict[str, Any], state: str) -> bool:
    """True when the row's binding already holds ``state`` and its successor, whatever its stamp time."""
    kept = {key: value for key, value in row["binding"].items() if key != "at"}
    return kept == {"state": state, "session": row["successor"]}


def _bind(store: RedisStore, slug: str, row: dict[str, Any], state: str) -> None:
    """Record ``state`` as the row's binding while its seat, read under the write's WATCH, still holds the successor
    at the attached generation; a seat taken since the pass read it leaves the row for the next pass."""
    from redis.exceptions import WatchError

    key = store.key(slug, "transfers")
    with store.redis.pipeline() as pipe:
        try:
            pipe.watch(key)
            seat = store.seats.watch(pipe, row["seat"])
            if seat.occupant != row["successor"] or seat.generation != row["generation"]:
                return
            current = get(store, slug, row["id"])
            current["binding"] = {"state": state, "at": now_ms(), "session": current["successor"]}
            pipe.multi()
            pipe.hset(key, row["id"], json.dumps(current))
            pipe.execute()
        except WatchError as exc:
            raise SwarmError("The transfer changed; retry the command") from exc


def normalized_next(slug: str, agent: AgentRecord, action: str) -> str:
    if agent.lane == "master" and agent.harness == "codex":
        from scripts.profiles.codex_master import next_action
        from scripts.swarm import capabilities

        return next_action(action, slug, not capabilities.of_agent(agent).requires_foreground_inbox_wait)
    return action


def confirm(
    store: RedisStore, slug: str, transfer: str, agent: AgentRecord, next_action: str, at: int
) -> dict[str, Any]:
    def change(row: dict[str, Any]) -> None:
        occupancy = store.seats.occupant(row["seat"])
        if (
            row["successor"] != agent.name
            or occupancy.occupant != agent.name
            or occupancy.generation != row["generation"]
        ):
            raise SwarmError("Only the current successor occupant can confirm this handoff")
        expected = normalized_next(slug, agent, row["next"])
        if not expected or next_action.strip() != expected:
            raise SwarmError("Confirm the first Next action exactly as written in the handoff")
        row["continuity"] = {"state": "confirmed", "at": at, "by": agent.name, "next": next_action.strip()}

    return _change(store, slug, transfer, change, agent.seat)


def priming(slug: str, transfer: dict[str, Any] | None, *, seated: bool = True) -> str:
    if not transfer or not transfer["handoff"]:
        return ""
    instruction = (
        "After reading the handoff in your seat brief, confirm you read it and will take its first Next action by running "
        if seated
        else "Read this handoff before continuing. Confirm you read it and will take its first Next action by running "
    )
    text = (
        instruction
        + f"agentihooks swarm {slug} confirm-handoff {transfer['id']} --next "
        + shlex.quote(transfer["next"])
    )
    if not seated:
        text += f"\n{transfer['handoff']}"
    return text


def _client(store: RedisStore) -> Any:
    return store.redis  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def _expired(row: dict[str, Any], now: int, agents: set[str], named: set[str]) -> bool:
    binding: dict[str, Any] = row["binding"]
    return (
        binding["state"] in ENDED
        and now - binding["at"] > PRUNE_AFTER_MS
        and row["id"] not in named
        and not {row["predecessor"], row["successor"]} & agents
    )


def prune(store: RedisStore, slug: str, now: int) -> list[str]:
    """Removes from the next scan page of the transfers hash every row whose binding ended over ``PRUNE_AFTER_MS``
    before ``now``, keeping rows a current agent handed or took over and rows a restore decision names; the scan
    position carries over to the next call, so successive calls sweep the whole hash one page at a time."""
    client = _client(store)
    key, mark = store.key(slug, "transfers"), store.key(slug, "transfers", "prune")
    cursor, page = client.hscan(key, int(client.get(mark) or 0), count=PRUNE_BATCH)
    found: list[AgentRecord] = store.agents(slug)  # pyright: ignore[reportUnknownMemberType]
    restored: list[dict[str, Any]] = store.restored(slug)  # pyright: ignore[reportUnknownMemberType]
    agents = {agent.name for agent in found}
    named = {str(entry.get("transfer", "")) for entry in restored}
    ended = [field for field, raw in page.items() if _expired(json.loads(raw), now, agents, named)][:PRUNE_BATCH]
    with client.pipeline(transaction=False) as pipe:
        if ended:
            pipe.hdel(key, *ended)
        if cursor:
            pipe.set(mark, cursor)
        else:
            pipe.delete(mark)
        pipe.execute()
    return [f"removed {len(ended)} ended handoff transfers"] if ended else []
