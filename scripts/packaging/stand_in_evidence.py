"""Read who acts as front door of a swarm, and what reached whom, from the shared store of any hive. Reads only: it
sends nothing, stops nothing and writes nothing to the store. Every time is in milliseconds."""

import time
from pathlib import Path
from typing import Any, cast

from scripts.hive import hive_state, registry, reports
from scripts.hive.join_report import host
from scripts.inbox.relay import RELAYED
from scripts.inbox.seats import seat_address
from scripts.inbox.store import Gone, InboxStore, Item
from scripts.scheduler.model import next_due
from scripts.swarm import master_start, operator_grace, progress_email, seat_crons
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore
from scripts.swarm_v2 import masters, stand_in

TAKEN = ("delivered", "read")
LOOK_BACK_MS = 24 * 3600 * 1000
Entries = list[dict[str, Any]]


def add(record: dict[str, Any], phase: str, store: RedisStore, phone: str = "") -> dict[str, Any]:
    """Put one reading of the swarm into the record and return it; the after reading also brings the history of the
    stand in record, the master launches and the cron receipts since the before reading."""
    slug, now_ms = record["slug"], int(time.time() * 1000)
    found = reading(store, slug, now_ms, phone)
    if phase == "during":
        record.setdefault("during", []).append(found)
        return found
    record[phase] = found
    if phase == "after":
        start = int(record["before"]["at"]) if record.get("before") else now_ms
        executions = store.execution_registry.records(slug)
        record["history"] = stand_in.history(store.redis, slug)
        record["launches"] = launches(store, executions, slug, start, now_ms)
        record["crons"], record["unnamed_crons"] = crons(store, slug, executions, start, now_ms)
    return found


def reading(store: RedisStore, slug: str, now_ms: int, phone: str = "") -> dict[str, Any]:
    held, leased = stand_in.current(store.redis, slug), stand_in.leased_by(store.redis, slug)
    front = seat_address(slug, MASTER)
    acting = held.seat if held.state else front
    live = [agent for agent in store.agents(slug) if agent.lane == MASTER and _live(store, agent, now_ms)]
    sitting = [agent for agent in live if (agent.seat or front) == acting]
    return {
        "at": now_ms,
        "seat": acting,
        "epoch": held.epoch,
        "hive": held.hive if held.state else leased,
        "front_sessions": [host(agent) for agent in live if (agent.seat or front) == front],
        "acting_sessions": [host(agent) for agent in sitting],
        "may_act": [acting] * bool(held.state) + [front] * bool(leased),
        "masters": {agent.seat or front: host(agent) for agent in live},
        "mail": _mail(store, slug),
        "phone": _phone(store, slug, sitting, phone, now_ms),
    }


def _live(store: RedisStore, agent: AgentRecord, now_ms: int) -> bool:
    """A session that has not ended, on a hive that beats and whose newer reports still name it."""
    beat = registry.show(store.redis, host(agent)) if host(agent) else None
    if agent.state in masters.GONE or beat is None or not registry.live(beat, now_ms):
        return False
    due = max(agent.started_at, agent.launched_at) + master_start.deadline_ms(agent)
    return not reports.Reports(store.redis).leaves_out(agent, due)


def _mail(store: RedisStore, slug: str) -> dict[str, Any] | None:
    """When the status mail last left, who sent it and when the next is due; None while the swarm has none. The sender is
    None for a mail recorded without one, and its hive empty for a session the swarm does not know."""
    kept = progress_email.read(store, Path(store.config(slug).repo).name, Path.home())
    if kept is None:
        return None
    sent, due, by = progress_email.sent_at(kept), progress_email.due_at(kept), progress_email.sent_by(kept)
    sender = None
    if by is not None:
        hives = {agent.name: host(agent) for agent in store.execution_registry.records(slug)}
        sender = {"seat": by["seat"], "name": by["agent"], "hive": hives.get(by["agent"], "")}
    return {"sent_at": sent and int(sent * 1000), "due_at": due and int(due * 1000), "sender": sender}


def _phone(store: RedisStore, slug: str, acting: list[AgentRecord], receipt: str, now_ms: int) -> dict[str, Any] | None:
    """The answer of the acting master the drill saw on his phone, in the words of whoever saw it, and whether the store
    says too that the operator talks to that master now. The store keeps no reply, so it cannot give the receipt."""
    if not receipt or not acting:
        return None
    agent = acting[0]
    talks = operator_grace.held(store.redis, slug, agent.name, now_ms)
    return {"seat": agent.seat, "hive": host(agent), "receipt": receipt, "talks": talks}


def launches(store: RedisStore, executions: list[AgentRecord], slug: str, start: int, end: int) -> list[dict[str, Any]]:
    """Each master launched from start to end, with the time its session took the seat."""
    front, found, seated = seat_address(slug, MASTER), list[dict[str, Any]](), dict[str, dict[str, int]]()
    for agent in executions:
        at = agent.launched_at or agent.started_at
        if agent.lane != MASTER or not start <= at <= end:
            continue
        seat = agent.seat or front
        if seat not in seated:
            seated[seat] = {}
            for entry in cast(Entries, cast(Any, store.seats).history(seat)):
                seated[seat].setdefault(entry.get("occupant", ""), entry["at"])
        taken = seated[seat].get(agent.name, at)
        found.append({"seat": seat, "name": agent.name, "hive": host(agent), "at": at, "seated_at": taken})
    return found


def slots(expression: str, start: int, end: int) -> list[int]:
    """The times the schedule names from start to end."""
    found: list[int] = []
    at = next_due(expression, "UTC", start / 1000 - 0.001)
    while at * 1000 <= end:
        found.append(int(at * 1000))
        at = next_due(expression, "UTC", at)
    return found


def crons(
    store: RedisStore, slug: str, executions: list[AgentRecord], start: int, end: int
) -> tuple[dict[str, Any], list[str]]:
    """The slots and receipts of each standing seat cron, by name, and the items of the code's own crons whose text is
    none of theirs. A cron is known by the fixed opening of its text, so one with an older text still counts."""
    seats = {agent.seat for agent in executions if agent.lane in (MASTER, SLAVE) and agent.seat}
    items = _items(store, sorted(seats | {seat_address(slug, MASTER), seat_address(slug, SLAVE)}), start, end)
    sessions = {agent.name: agent for agent in executions}
    named: dict[str, Any] = {}
    known: set[str] = set()
    for cron in seat_crons.CRONS:
        opening, due = cron.prompt.partition("{")[0], slots(cron.expression, start - LOOK_BACK_MS, end)
        mine = [(item, entries) for item, entries in items if item.text.startswith(opening)]
        known |= {item.id for item, _ in mine}
        receipts = [_receipt(item, entries, due, sessions, slug) for item, entries in mine]
        named[cron.name] = {"slots": [slot for slot in due if slot >= start], "receipts": receipts}
    return named, [item.id for item, _ in items if item.id not in known]


def _items(store: RedisStore, addresses: list[str], start: int, end: int) -> list[tuple[Item, Entries]]:
    """The items of the code's own seat crons made from start to end, of every hive's inbox, each with its history."""
    found: dict[str, tuple[Item, Entries]] = {}
    for world in ("", *hive_state.index(store.redis)):
        inbox = InboxStore(store.redis, world=world)
        for address in addresses:
            for item_id in store.redis.zrangebyscore(inbox.key("address", address), start, end):
                try:
                    item = inbox.get(item_id)
                except Gone:
                    continue
                if item.scheduler_cron and item.sender in seat_crons.CODE_OWNERS and item.reason != RELAYED:
                    found[item.id] = (item, cast(Entries, cast(Any, inbox).history(item.id)))
    return list(found.values())


def _receipt(
    item: Item, entries: Entries, due: list[int], sessions: dict[str, AgentRecord], slug: str
) -> dict[str, Any]:
    """One firing: the last slot at or before it, where it lies now, and each session that took it, with its seat and
    hive at the time."""
    taken: list[dict[str, Any]] = []
    for entry in entries:
        if entry.get("state") in TAKEN:
            by = sessions.get(entry["by"])
            place = {"seat": by.seat, "hive": host(by)} if by else {"seat": item.address, "hive": ""}
            taken.append({"at": entry["at"], "name": entry["by"], **place})
    given_back = {stand_in.RETURNED.format(seat=seat_address(slug, lane)) for lane in (MASTER, SLAVE)}
    return {
        "id": item.id,
        "slot": max((slot for slot in due if slot <= item.created_at), default=None),
        "at": item.created_at,
        "address": item.address,
        "given_back": any(entry.get("reason") in given_back for entry in entries),
        "taken": taken,
    }
