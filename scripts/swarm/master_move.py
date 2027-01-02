"""Move the master seat to another hive: after its hive's heartbeat goes quiet, or on the operator's master move. A
start that replaces a silent front door master takes the seat from it here first."""

import json
import os
import sys
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, NoReturn

from scripts.handoff import transfers
from scripts.hive import handoff_order, placement, registry
from scripts.inbox.seats import seat_address
from scripts.inbox.store import InboxStore
from scripts.swarm import affinity, master_start, operator_grace, seat_fence
from scripts.swarm.operator_grace import HANDED_OFF
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_v2 import masters, stand_in, takeover

LOST = "hive-lost"
SUPERSEDED = seat_fence.KEY
DRAIN_ORDERS = "master-drain-orders"
LIFTED = "hive {hive} takes agents again"
STAYS = "another master takes the duties once hive {hive} falls silent"
RECOVERY = """## Intent
Continue as the master of {slug}; the hive {hive} that ran {name} stopped its heartbeat {seconds} seconds ago.

## Done
unknown: {name} left no handoff document before its hive went quiet.

## Stopped at
unknown: the last step {name} took on {hive} was never reported.

## Decisions and promises
unknown: none recorded outside the ledger and the master inbox.

## Next
Re-read the ledger and the master inbox, then continue as master.

## Read first
- inbox:master

<!-- handoff complete -->
"""
ORDER = (
    "The operator moved the master to hive {to}; you run on {current}. Finish the step you are on, then hand off "
    "with the handoff skill: Handoff v2 carrying every pending decision and its asker, the messages you hold, what "
    "each claimed task needs, your audit plan and every operator override still in force. Run agentihooks swarm "
    "{slug} handoff <doc> --reason operator and stop. The runtime starts your successor on hive {to} in the master "
    "seat."
)


ACCOUNT_MOVED = (
    "The master now runs on {harness} account {account}; it moved from account {previous}. "
    "Open that account on claude.ai to reach it."
)


def fenced(hive: str) -> str:
    return f"{registry.key(hive)}:fenced"


def _key(store, slug):
    return store.key(slug, "master-move")


def pending(store, slug):
    raw = store.redis.get(_key(store, slug))
    return json.loads(raw) if raw else None


def target(
    store: RedisStore, config: SwarmConfig, master: AgentRecord, now_ms: int, to: str = ""
) -> str | placement.Wait:
    from scripts.hive.launch import _by_origin, loaded_hives

    known, front = placement.for_swarm(loaded_hives(store), config.slug), masters.is_lead(config.slug, master)
    home = stand_in.front_home(store.redis, config.slug) if front else None
    hives = placement.master_hosts(known, config.master_hives, now_ms, front, home)
    if isinstance(hives, placement.Wait):
        return hives
    hives = _by_origin([hive for hive in hives if to in ("", hive["id"])], config.repo)
    return placement.place(MASTER, master.harness, master.account, master.route_kind, config.repo, hives, now_ms)


def _seat(slug: str, master: AgentRecord) -> str:
    return seat_address(slug, MASTER) if masters.is_lead(slug, master) else master.seat


def _lost(
    slug: str, config: SwarmConfig, store: RedisStore, runtime: Any, now_ms: int
) -> list[tuple[AgentRecord, int]]:
    """The first unfinished master of each seat no live master holds, with how long its hive has been silent."""
    seats: dict[str, list[AgentRecord]] = {}
    for agent in store.agents(slug):
        if agent.lane == MASTER and agent.state != "finished":
            seats.setdefault(_seat(slug, agent), []).append(agent)
    silent = {seat: takeover.silent_ms(store, config, held[0].hive, now_ms) for seat, held in seats.items()}
    if not any(silent.values()):
        return []
    live = runtime.live_names()
    return [
        (held[0], silent[seat]) for seat, held in seats.items() if silent[seat] and not live & {a.name for a in held}
    ]


def _unreachable(*_: object, **__: object) -> NoReturn:
    raise OSError("the worktree is on the silent hive")


def _repin(store: RedisStore, slug: str, now_ms: int) -> None:
    """Forget the target of a move whose hive went silent or drains before the successor started there."""
    found = pending(store, slug)
    if not (found and found["state"] == "moving" and found["to"]):
        return
    record = registry.show(store.redis, found["to"])
    if record is None or not registry.live(record, now_ms) or record.get("draining") == placement.YES:
        store.redis.set(_key(store, slug), json.dumps({**found, "to": ""}))


def fail_over(slug: str, config: SwarmConfig, store: RedisStore, runtime: Any, now_ms: int) -> list[str]:
    """Move every master off a hive silent past the grace, but for those the stand in keeps: a front door another
    master stands in for is neither fenced nor replaced."""
    _repin(store, slug, now_ms)
    lost = _lost(slug, config, store, runtime, now_ms)
    switched = takeover.settle(slug, config, store, lost, runtime, now_ms)
    left = [
        _leave(slug, config, store, master, age, now_ms) for master, age in lost if master.name not in switched.held
    ]
    return [*switched.said, *left]


def _leave(slug: str, config: SwarmConfig, store: RedisStore, master: AgentRecord, age: int, now_ms: int) -> str:
    front = masters.is_lead(slug, master)
    chosen = target(store, config, master, now_ms) if front else ""
    _hand_on(slug, store, master, age, now_ms)
    generation = store.seats.occupy(master.seat, master.name, now_ms)
    from scripts.swarm_v2 import slave_seats

    slaves = _fence(slug, store, master, generation, now_ms)
    slave_seats.retire_fenced(slug, store, slaves, now_ms)
    if front:
        _await_successor(slug, store, master, chosen if isinstance(chosen, str) else "", now_ms)
    operator_grace.end(store, slug, master)
    return f"moved master {master.name} off lost hive {master.hive}"


def start_again(
    slug: str, config: SwarmConfig, store: RedisStore, master: AgentRecord, silent_ms: int, now_ms: int
) -> str:
    """End the front door whose session died with its machine, with the handoff of a lost master, so the normal launch
    starts the next one. It gets no fence: its hive is back and runs nothing of it."""
    chosen = target(store, config, master, now_ms)
    _hand_on(slug, store, master, silent_ms, now_ms)
    _await_successor(slug, store, master, chosen if isinstance(chosen, str) else "", now_ms)
    operator_grace.end(store, slug, master)
    return f"ended master {master.name}, whose session died with hive {master.hive}; the next one starts there"


def _hand_on(slug: str, store: RedisStore, master: AgentRecord, age: int, now_ms: int) -> None:
    """Leave the handoff a lost master could not write."""
    from scripts.handoff import envelope

    task = MASTER if masters.is_lead(slug, master) else master.task
    text = RECOVERY.format(slug=slug, name=master.name, hive=master.hive, seconds=age // 1000)
    text = text.replace("- inbox:master\n", f"- inbox:{task}\n")
    built = envelope.build(store, slug, master, "succession", None, now_ms, run=_unreachable)
    store.put_handoff(slug, task, text, seat=master.seat, envelope=envelope.orders_unread(built, master))
    transfers.record(store, slug, master, LOST, text, now_ms)


def _await_successor(slug: str, store: RedisStore, master: AgentRecord, to: str, now_ms: int) -> None:
    """Pin the next front door to hive ``to`` and to a login when the lost one ran on one."""
    found = {"from": master.hive, "to": to, "master": master.name, "state": "moving", "at": now_ms}
    login = {placement.LOGIN_ONLY: True} if master.route_kind in placement.LOGIN_ROUTES else {}
    store.redis.set(_key(store, slug), json.dumps({**found, **login}))


def _fence(slug: str, store: RedisStore, master: AgentRecord, generation: int, now_ms: int) -> list[AgentRecord]:
    """Order the silent hive to end the master and the slave beside it once it returns, before it takes work again."""
    from scripts.swarm_v2 import slave_seats

    beside = slave_seats.slave_seat_address(slug, _seat(slug, master))
    slaves = [
        agent
        for agent in store.agents(slug)
        if agent.lane == SLAVE and agent.seat == beside and agent.hive == master.hive and agent.execution_id
    ]
    fence = json.dumps({"slug": slug, "generation": generation, "at": now_ms})
    executions = [master.execution_id, *(agent.execution_id for agent in slaves)]
    store.redis.hset(fenced(master.hive), mapping=dict.fromkeys(executions, fence))
    seat_fence.mark(store.redis, slug, master.name, now_ms)
    return slaves


def superseded(store: RedisStore, slug: str, name: str) -> bool:
    """Whether another master replaced this one while it was silent; one that comes back is ended, never adopted."""
    return seat_fence.replaced(store.redis, slug, name)


def holders(store: RedisStore, slug: str) -> dict[str, AgentRecord]:
    """The masters that hold the front door seat by any record: the listed ones not finished, the seat's current
    execution and the seat's occupant, because the tick may have dropped the agent record of a master it lost. One that
    handed off its seat or was replaced holds it no longer."""
    seat = seat_address(slug, MASTER)
    listed = [agent for agent in store.agents(slug) if masters.is_lead(slug, agent) and agent.state != "finished"]
    current = store.execution_occupants(slug).get(seat)
    occupant = store.seats.occupant(seat).occupant
    records = [*listed, *([current] if current else []), *([AgentRecord(occupant, MASTER, MASTER)] if occupant else [])]
    found = {record.name: record for record in reversed(records)}
    return {
        name: record
        for name, record in found.items()
        if not (_handed_off(store, seat, name) or superseded(store, slug, name))
    }


def _handed_off(store: RedisStore, seat: str, name: str) -> bool:
    return store.seats.left(name, seat) and store.seats.exit_of(name).get("reason") == HANDED_OFF


def reported_at(store: RedisStore, slug: str) -> int:
    """When the hooks of a front door master last beat, 0 for never: proof of a live session that no hive reports."""
    return max((master_start.beat_at(store, slug, agent) for agent in holders(store, slug).values()), default=0)


def supersede(store: RedisStore, slug: str, live: set[str], now_ms: int) -> list[str]:
    """Take the front door seat from every holder that is not live, before a start places another master: mark it as
    replaced, order its silent hive to end it and finish its current record. Returns their names."""
    from scripts.swarm import master_fallback

    gone = {name: agent for name, agent in holders(store, slug).items() if name not in live}
    current = store.execution_occupants(slug).get(seat_address(slug, MASTER))
    listed = {agent.name for agent in store.agents(slug)}
    ended: list[str] = []
    for name, agent in gone.items():
        beat = master_start.beat_at(store, slug, agent)
        if beat > 0 and now_ms - beat < master_fallback.minutes(os.environ) * 60_000:
            continue
        seat_fence.mark(store.redis, slug, name, now_ms)
        if agent.hive and agent.execution_id and _hive_silent(store, agent.hive, now_ms):
            _order_end(slug, store, agent, now_ms)
        stale = bool(agent.execution_id) and (current is None or agent.execution_id != current.execution_id)
        if name in listed and agent.state not in ("finished", "ended") and not stale:
            operator_grace.end(store, slug, agent)
        print(f"ended master {name} rule=supersede beat_age_ms={now_ms - beat if beat else 'never'}", file=sys.stderr)
        ended.append(name)
    return sorted(ended)


def _hive_silent(store: RedisStore, hive: str, now_ms: int) -> bool:
    record = registry.show(store.redis, hive)
    return record is not None and not registry.live(record, now_ms)


def _order_end(slug: str, store: RedisStore, master: AgentRecord, now_ms: int) -> None:
    """Order the silent hive as a move off it does. A member's login may write no other hive's order; the mark alone
    then refuses the master when it returns."""
    from scripts.storage.errors import StoreError

    generation = store.seats.occupant(_seat(slug, master)).generation
    try:
        _fence(slug, store, master, generation, now_ms)
    except StoreError as refused:
        print(f"hive {master.hive} has no order to end {master.name}: {refused}", file=sys.stderr)


@contextmanager
def restored(store: RedisStore, slug: str, master: AgentRecord, now_ms: int) -> Generator[None]:
    """Lift the mark and the end order of a master the operator brings back while the block resumes it; a resume that
    fails marks it again."""
    lifted = seat_fence.lift(store.redis, slug, master.name)
    if lifted and master.hive and master.execution_id:
        store.redis.hdel(fenced(master.hive), master.execution_id)
    try:
        yield
    except BaseException:
        if lifted:
            seat_fence.mark(store.redis, slug, master.name, now_ms)
        raise


def refuge(store: RedisStore, config: SwarmConfig, master: AgentRecord, now_ms: int) -> str:
    """The other admitted hive that can take the master now, on a claude ai login when it runs on one, else empty."""
    from scripts.hive.launch import _by_origin, loaded_hives

    known, front = placement.for_swarm(loaded_hives(store), config.slug), masters.is_lead(config.slug, master)
    home = stand_in.front_home(store.redis, config.slug) if front else None
    hives = placement.master_hosts(known, config.master_hives, now_ms, front, home)
    if isinstance(hives, placement.Wait):
        return ""
    others = _by_origin([hive for hive in hives if hive["id"] != master.hive], config.repo)
    if front and master.route_kind in placement.LOGIN_ROUTES:
        others = [hive for hive in others if placement.hosts_login(hive)]
    placed = placement.place_master(master.harness, "", config.repo, others, now_ms, front)
    return placed.hive if isinstance(placed, placement.MasterPlacement) else ""


def drain_orders(slug: str, config: SwarmConfig, store: RedisStore, now_ms: int) -> list[str]:
    """Order each working master on a draining hive to hand off, once per drain while another hive can take it, and
    withdraw the order when the drain lifts first. A front door another master can stand in for stays. The order of a
    master that left ends, so its successor never reads it."""
    key, inbox, actions = store.key(slug, DRAIN_ORDERS), InboxStore(store.redis), list[str]()
    held: dict[str, str] = json.loads(store.redis.get(key) or "{}")
    kept = dict(held)
    working = {agent.name: agent for agent in store.agents(slug) if agent.lane == MASTER and agent.state == "working"}
    for name in sorted(held.keys() - working.keys()):
        inbox.settle_everywhere(kept.pop(name), handoff_order.SENDER, "done", f"{name} left its hive")
    for name, master in working.items():
        record = registry.show(store.redis, master.hive) if master.hive else None
        draining = (record or {}).get("draining") == placement.YES
        stays = draining and takeover.stands_ready(store, slug, master, now_ms)
        if name in held and (stays or not draining):
            lifted = (STAYS if stays else LIFTED).format(hive=master.hive)
            inbox.settle_everywhere(kept.pop(name), handoff_order.SENDER, "cancel", lifted)
            actions.append(f"withdrew the drain order of master {name}: {lifted}")
        if name in held or stays or not draining or _leaving(store, slug, inbox, name):
            continue
        if refuge(store, config, master, now_ms):
            text = handoff_order.LEAVE.format(hive=master.hive, slug=slug)
            kept[name] = inbox.send(handoff_order.SENDER, name, text).id
            actions.append(f"ordered master {name} off draining hive {master.hive}")
    if kept != held:
        store.redis.set(key, json.dumps(kept))
    return actions


def _leaving(store: RedisStore, slug: str, inbox: InboxStore, name: str) -> bool:
    """Whether the master already holds an order to leave its hive, from the operator, a hive stop or a removal."""
    moved = pending(store, slug) or {}
    return moved.get("master") == name or any(
        handoff_order.is_order(item) for world in inbox.worlds() for item in world.open_mail(name)
    )


def order(store: RedisStore, slug: str, to: str, now_ms: int) -> dict[str, Any]:
    """Order the live master to hand off so its successor starts on hive to."""
    master = affinity.live_master(store, slug)
    if master is None:
        raise SwarmError("no live master to move")
    if to == master.hive:
        raise SwarmError(f"the master already runs on hive {to}")
    listed = store.config(slug).master_hives
    if listed and to not in listed:
        raise SwarmError(f"hive {to} is not in the master hive list: {', '.join(listed)}")
    record = registry.show(store.redis, to)
    if record is None or not registry.live(record, now_ms):
        raise SwarmError(f"hive {to} is not live")
    chosen = target(store, store.config(slug), master, now_ms, to)
    if isinstance(chosen, placement.Wait):
        raise SwarmError(f"the master cannot move to hive {to}: {chosen.reason}")
    _withdraw(store, slug)
    text = ORDER.format(to=to, current=master.hive or "this machine", slug=slug)
    item = InboxStore(store.redis).send("operator", master.seat or master.name, text)
    found = {"from": master.hive, "to": to, "master": master.name, "item": item.id, "state": "ordered"}
    found.update(reason="", at=now_ms)
    store.redis.set(_key(store, slug), json.dumps(found))
    return found


def _withdraw(store: RedisStore, slug: str) -> None:
    found = pending(store, slug)
    if found and found.get("item"):
        InboxStore(store.redis).settle_everywhere(found["item"], "operator", "cancel", "the master move was replaced")


def pinned(store: RedisStore, slug: str, task: dict[str, Any], transfer: dict[str, Any] | None) -> dict[str, Any]:
    """The successor task pinned to the move's hive and login, only when its transfer follows the master the move
    named; a retry drops the pin of an earlier try."""
    found = pending(store, slug)
    if not (found and transfer and found["master"] == transfer["predecessor"]):
        return task
    kept = {name: value for name, value in task.items() if name != "hive"}
    pin = {"hive": found["to"]} if found["to"] else {}
    login = {placement.LOGIN_ONLY: True} if found.get(placement.LOGIN_ONLY) else {}
    return {**kept, **pin, **login}


def placed(store: RedisStore, slug: str) -> None:
    found, inbox = pending(store, slug), InboxStore(store.redis)
    item = inbox.find(found["item"], "master-move") if found and found.get("item") else None
    if item:
        inbox.settle_everywhere(item.id, item.address, "done", "the master moved to its hive")
    store.redis.delete(_key(store, slug))


def account_moved(slug, task, record, client=None):
    """Tell the operator in ledger chat when a master successor runs on another account than its predecessor."""
    from scripts.swarm.ledger_client import LedgerClient

    previous = ((task.get("handoff_envelope") or {}).get("launch") or {}).get("account") or ""
    if not (previous and record.account) or previous == record.account:
        return []
    text = ACCOUNT_MOVED.format(harness=record.harness, account=record.account, previous=previous)
    (client or LedgerClient()).say(slug, text)
    return [f"master {record.name} moved from account {previous} to {record.account}"]
