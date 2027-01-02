"""Durable agent inbox in Redis: message items indexed by address, each with an append-only history.

History entries are state transitions (a `state` key) or wake and escalation steps (an `event` key).
"""

import collections
import functools
import json
import os
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields, replace
from typing import TYPE_CHECKING, Any

from scripts.inbox.seats import SeatRegistry, is_seat, master_of
from scripts.swarm.keyspace import ROOT
from scripts.swarm.naming import NameRegistry, legacy_slug, parse
from scripts.ttl import DEFAULT_TTL_MS

if TYPE_CHECKING:
    from scripts.swarm_v2.master_fence import Crossing

PREFIX = f"{ROOT}:inbox"
NOTIFY = f"{PREFIX}:notify"
MOVE_ATTEMPTS = 3
SETTLED_EXITS = "exits-settled"
REOPENED_EXITS = "exits-reopened"
REOPENED_LIFE_S = 86_400
OWED_NOTICES = "owed-notices"
# The swarm Redis over TLS closes connections mid pipeline on reads of a thousand item rows or more.
ROW_BATCH = 500
RAMP_ROWS = 50
STATES = ("pending", "delivered", "confirmed", "read", "done", "blocked", "handed_off", "cancelled")
REDELIVER_ENV = "AGENTIHOOKS_INBOX_REDELIVER_S"
DEFAULT_REDELIVER_S = 300
OWNER_TTL_ENV = "AGENTIHOOKS_INBOX_OWNER_TTL_S"
DEFAULT_OWNER_TTL_S = 30
REDELIVERED = "redelivered: never confirmed inside the redelivery window"
REDELIVERER = "inbox"
RECLAIMED = "returned to the master pool: its master is gone"
ANSWER_REFUSED = "reopened: its answer was refused by the ledger page"
LEDGER_REFUSAL = "cancelled: refused by the ledger page"
CLOSED = ("done", "blocked", "handed_off", "cancelled")
OPEN = tuple(state for state in STATES if state not in CLOSED)
CLOSE_KINDS = {"done": "done", "handoff": "handed_off", "blocked": "blocked", "cancel": "cancelled"}
NEEDS_DETAIL = {"handoff": "the address the work went to", "blocked": "what it is blocked on"}
OPERATOR = "operator"
POOL_HOLDER = "pool_holder"
POOL_SKIP = "pool_skip"
ITEM_KEYS = ("item", "history", "entry")
ENDING = "ending"
CLOSED_NAMES = "closed-names"
CLOSED_LIFE_S = DEFAULT_TTL_MS // 1000
OPEN_LIFE_S = 10 * 365 * 86_400
SWEEP_ROWS = 1000
SWEEP_EVERY_MS = 600_000
SWEEP_RETRY_MS = 3_600_000


class InboxError(RuntimeError):
    pass


class DuplicateItem(InboxError):
    pass


class Unreachable(InboxError):
    pass


class Contended(InboxError):
    pass


class Moved(InboxError):
    pass


class Gone(InboxError):
    pass


def new_item_id():
    return uuid.uuid4().hex[:12]


@dataclass(frozen=True)
class Item:
    id: str
    sender: str
    address: str
    text: str
    state: str
    created_at: int
    updated_at: int
    reason: str = ""
    ref: str = ""
    sequence: int = 0
    fyi: bool = False
    task: str = ""
    delivery_session: str = ""
    scheduler_cron: bool = False


@dataclass(frozen=True)
class _Handoff:
    address: str
    receipt: str


def now_ms():
    return time.time_ns() // 1_000_000


def prefix(world):
    from scripts.hive import scope

    return f"{scope.root(world)}:inbox"


def owner_key(recipient, world=None):
    """world is the inbox's hive member; None takes this process's own."""
    from scripts.hive import scope

    return f"{prefix(scope.member() if world is None else world)}:owner:{recipient}"


def owner_ttl_s(environ=None):
    env = os.environ if environ is None else environ
    return max(1, int(env.get(OWNER_TTL_ENV) or DEFAULT_OWNER_TTL_S))


def redelivery_ms(environ=None):
    env = os.environ if environ is None else environ
    return int(env.get(REDELIVER_ENV) or DEFAULT_REDELIVER_S) * 1000


def replied(answer_id):
    return f"replied with message {answer_id}"


def close_reason(kind: str, detail: str = "") -> tuple[str, str]:
    detail = detail.strip()
    if kind not in CLOSE_KINDS:
        raise InboxError(f"closing needs a reason: one of {', '.join(CLOSE_KINDS)}")
    if kind in NEEDS_DETAIL and not detail:
        raise InboxError(f"{kind} needs {NEEDS_DETAIL[kind]}")
    if kind == "handoff":
        return CLOSE_KINDS[kind], f"handed off to {detail}"
    if kind == "blocked":
        return CLOSE_KINDS[kind], f"blocked on {detail}"
    return CLOSE_KINDS[kind], CLOSE_KINDS[kind] + (f": {detail}" if detail else "")


def handoff_address(detail: str) -> str:
    return (detail.split(maxsplit=1) or [""])[0]


def ramped(item_ids: list[str]) -> list[list[str]]:
    """item_ids in order, in chunks of RAMP_ROWS that double up to ROW_BATCH."""
    chunks: list[list[str]] = []
    start = 0
    for step in range(len(item_ids)):
        if start >= len(item_ids):
            break
        size = min(RAMP_ROWS << step, ROW_BATCH)
        chunks.append(item_ids[start : start + size])
        start += size
    return chunks


class InboxStore:
    def __init__(
        self,
        redis: Any,
        *,
        persist: Any = None,
        session_id: str = "",
        world: str | None = None,
        scheduler_cron: bool = False,
        keep_seat: bool = False,
    ) -> None:
        """world is the hive member whose keys hold this inbox, '' for the controller's; it defaults to this process's
        own member."""
        from scripts.hive import scope

        if redis is None:
            raise InboxError("no Redis client; the inbox refuses to run without it")
        self.redis = redis
        self.persist = persist
        self.session_id = session_id
        self.scheduler_cron = scheduler_cron
        self.keep_seat = keep_seat
        self.seats = SeatRegistry(redis)
        self.names = NameRegistry(redis)
        self.world = scope.member() if world is None else world
        self.prefix = prefix(self.world)

    def key(self, *parts: str) -> str:
        return ":".join((self.prefix, *parts))

    def home(self, address: str) -> str:
        """The hive member whose keys hold address's inbox: the member that runs it or its seat's occupant."""
        from scripts.hive import scope

        if not scope.joined(self.redis):
            return ""
        slug, receiver = self._receiver(address)
        return scope.host(self.redis, slug, receiver) if slug else ""

    def _receiver(self, address: str) -> tuple[str, str]:
        """The swarm, '' for none, and the current name of the agent that receives address's mail."""
        receiver = self.names.resolve(self.seats.occupant(address).occupant if is_seat(address) else address)
        return self.names.slug_of(receiver), receiver

    def holders(self, address: str) -> list["InboxStore"]:
        """The inboxes that can hold address's mail: the controller's, the one of the hive its receiver is placed on
        and this one, where mail waits to be passed on."""
        from scripts.hive import scope

        slug, receiver = self._receiver(address)
        placed = scope.placement(self.redis, slug, receiver) if slug else ""
        worlds = dict.fromkeys(("", placed, self.world))
        return [InboxStore(self.redis, persist=self.persist, world=world) for world in worlds]

    def homes(self, addresses: list[str]) -> dict[str, str]:
        """``home`` of each of ``addresses``, in reads whose number does not grow with them."""
        from scripts.hive import scope

        if not scope.joined(self.redis):
            return dict.fromkeys(addresses, "")
        held = self.seats.occupants(address for address in addresses if is_seat(address))
        receivers = {address: held[address].occupant if address in held else address for address in addresses}
        resolved = self.names.resolve_many(sorted(set(receivers.values())))
        swarms: dict[str, list[str]] = {}
        for name, slug in self.names.slugs_of(sorted(set(resolved.values()))).items():
            if slug:
                swarms.setdefault(slug, []).append(name)
        placed: dict[str, str] = {}
        for slug, names in swarms.items():
            placed.update(scope.hosts(self.redis, slug, names))
        return {address: placed.get(resolved[receiver], "") for address, receiver in receivers.items()}

    def worlds(self) -> list["InboxStore"]:
        """This inbox and, for the controller's, each joined hive member's, which holds the mail of the agents that
        member runs."""
        from scripts.hive import scope

        if self.world or scope.member():
            return [self]
        return [self, *(InboxStore(self.redis, persist=self.persist, world=m) for m in scope.members(self.redis))]

    @functools.cached_property
    def pool(self):
        from scripts.inbox.pool import MasterPool

        return MasterPool(self)

    def receiver_task(self, address: str) -> str:
        from scripts.inbox.seats import is_seat, master_of
        from scripts.swarm.store import MASTER, RedisStore

        address = self.names.resolve(address)
        master = master_of(address, self.names)
        if not master:
            return ""
        receiver = self.seats.occupant(address).occupant if is_seat(address) else address
        task = RedisStore(self.redis).execution_registry.current_task(master.split("@", 1)[1], receiver)
        return task if task and task != MASTER else ""

    def send(
        self, sender: str, address: str, text: str, ref: str = "", fyi: bool = False, task: str = "", item_id: str = ""
    ) -> Item:
        """ref names the ledger write an operator item carries, for the seen marks; fyi marks an item that needs no
        work, so a bare close names no outcome; a given item_id refuses a second write of that item."""
        if not (sender and address and text.strip()):
            raise InboxError("a message needs a sender, an address and text")
        from scripts.hive import scope
        from scripts.swarm_v2 import slave_seats

        requested = self.names.resolve(address)
        sender = self.names.resolve(sender)
        requested, address = self.pool.rerouted(requested, self.seats.recipient(requested))
        aimed = address
        if not self.keep_seat:
            address = slave_seats.reroute_item(self.redis, sender, address, scheduler_cron=self.scheduler_cron, ref=ref)
        home = self.home(address)
        if home != self.world and not scope.member():
            routed = InboxStore(
                self.redis,
                persist=self.persist,
                world=home,
                scheduler_cron=self.scheduler_cron,
                keep_seat=self.keep_seat,
            )
            return routed.send(sender, requested, text, ref, fyi, task, item_id)
        at = now_ms()
        item = Item(
            item_id or new_item_id(),
            sender,
            address,
            text,
            "pending",
            at,
            at,
            ref=ref,
            sequence=self.redis.incr(self.key("sequence", address)),
            fyi=fyi,
            task=task,
            scheduler_cron=self.scheduler_cron,
        )
        key = self.key("item", item.id)
        pooled = home == self.world and requested == address and not self.keep_seat
        masters = self.pool.masters_for(sender, address) if pooled else []
        stands_in = slave_seats.stands_in(self.redis, aimed, address)
        with self.redis.pipeline() as pipe:
            if item_id:
                pipe.watch(key)
                if pipe.exists(key):
                    self.renew(item.id)
                    raise DuplicateItem(f"message {item.id} was already sent")
                pipe.multi()
            pipe.hset(key, mapping=_fields(item))
            pipe.zadd(self.key("address", address), {item.id: at})
            pipe.zadd(self.key("open", address), {item.id: at})
            self._reopen_exit(pipe, address)
            pipe.incr(self.key("open-size", address))
            if masters:
                self.pool.stage_add(pipe, item)
            else:
                pipe.zadd(self.key("pending", address), {item.id: at})
                pipe.sadd(self.key("waiting"), address)
            pipe.rpush(self.key("history", item.id), _entry("pending", sender, stands_in, at))
            pipe.sadd(self.key("wake-outbox"), item.id)
            if self.persist is not None:
                self.persist(pipe)
            pipe.publish(NOTIFY, address)
            pipe.execute()
        if masters:
            from scripts.inbox.pool import slug_of

            self.pool.distribute(slug_of(address))
        else:
            from scripts.inbox import bus

            bus.publish(item, self.names)
        return item

    def renew(self, item_id: str) -> None:
        """Give a closed item its whole life again, so a sender that keeps asking for a fixed id finds it refused."""
        from scripts.swarm.store_faults import Changed

        key = self.key("item", item_id)
        with self.redis.pipeline() as pipe:
            try:
                pipe.watch(key)
                state, address = pipe.hmget(key, "state", "address")
                if state in CLOSED:
                    pipe.multi()
                    self.stage_end(pipe, item_id, address)
                    pipe.execute()
            except Changed:
                return

    def stage_end(self, pipe: Any, item_id: str, address: str) -> None:
        """pipe is in MULTI: a closed item, its history and its ledger entry end CLOSED_LIFE_S from now, and the
        sweep then drops the id from the indexes of address."""
        for kind in ITEM_KEYS:
            pipe.expire(self.key(kind, item_id), CLOSED_LIFE_S)
        pipe.zadd(self.key(ENDING), {_ending(item_id, address): now_ms() + CLOSED_LIFE_S * 1000})

    def stage_keep(self, pipe: Any, item_id: str, address: str) -> None:
        """pipe is in MULTI: an open item loses the end its closed copy under these keys was given; ten years stand for
        none, because the swarm Redis users may not send PERSIST."""
        for kind in ITEM_KEYS:
            pipe.expire(self.key(kind, item_id), OPEN_LIFE_S, xx=True)
        pipe.zrem(self.key(ENDING), _ending(item_id, address))

    def note_closed(self, pipe: Any, item_id: str, address: str) -> None:
        """Note an item that closed, for the hub: only its login may remove the item's send name from the bus."""
        pipe.zadd(self.key(CLOSED_NAMES), {_ending(item_id, address): now_ms()})

    def closed_names(self, now: int, limit: int) -> list[tuple[str, str]]:
        """The id and the address of at most limit noted items, the one that waits longest first."""
        rows: list[str] = self.redis.zrangebyscore(self.key(CLOSED_NAMES), "-inf", now, start=0, num=limit)
        return [(item_id, address) for item_id, _, address in (row.partition("\n") for row in rows)]

    def drop_note(self, item_id: str, address: str) -> None:
        self.redis.zrem(self.key(CLOSED_NAMES), _ending(item_id, address))

    def put_off_note(self, item_id: str, address: str, until: int) -> None:
        self.redis.zadd(self.key(CLOSED_NAMES), {_ending(item_id, address): until}, xx=True)

    def endings(self, addresses: list[str]) -> dict[str, dict[str, float]]:
        """The closed items of addresses in the ending index and in the notes for the hub, by key, each with its time."""
        held = set(addresses)
        found: dict[str, dict[str, float]] = {}
        for key in (self.key(ENDING), self.key(CLOSED_NAMES)):
            rows: list[tuple[str, float]] = self.redis.zrange(key, 0, -1, withscores=True)
            found[key] = {member: at for member, at in rows if member.partition("\n")[2] in held}
        return found

    def _sweep_ended(self, now: int) -> None:
        """Drop the closed items whose life ended from the indexes of their addresses; one that still has a record is
        looked at again after SWEEP_RETRY_MS. The next sweep waits SWEEP_EVERY_MS, unless this one took a full page."""
        index = self.key(ENDING)
        due: list[str] = self.redis.zrangebyscore(index, "-inf", now, start=0, num=SWEEP_ROWS)
        owners = {item_id: address for item_id, _, address in (member.partition("\n") for member in due)}
        ended = {_ending(item_id, owners[item_id]) for item_id in self._drop_missing(owners)}
        if ended:
            self.redis.zrem(index, *ended)
        if kept := {member: now + SWEEP_RETRY_MS for member in due if member not in ended}:
            self.redis.zadd(index, kept, xx=True)
        if len(due) < SWEEP_ROWS:
            self.redis.set(self.key(ENDING, "after"), now + SWEEP_EVERY_MS)

    def get(self, item_id: str) -> Item:
        return _item(self.redis.hgetall(self.key("item", item_id)), item_id)

    def locate(self, item_id: str) -> Item:
        """The item with this id from the first of worlds() that holds it; Gone when none does."""
        return self._first_held(self.worlds(), item_id)

    def locate_anywhere(self, item_id: str) -> Item:
        """The item with this id from this inbox, else from the controller's or any indexed hive's, whichever process
        asks; Gone when none holds it."""
        return self._first_held(self._every_store(), item_id)

    def _every_store(self) -> Iterator["InboxStore"]:
        from scripts.hive import hive_state

        yield self
        for world in ("", *hive_state.index(self.redis)):
            if world != self.world:
                yield InboxStore(self.redis, persist=self.persist, world=world)

    def _first_held(self, stores: Iterable["InboxStore"], item_id: str) -> Item:
        for held in stores:
            try:
                return held.get(item_id)
            except Gone:
                continue
        raise Gone(f"no message {item_id}")

    def receiving(self, item_id: str) -> Item:
        """The item with this id from the first of worlds() that holds it at its address, passing over the cancelled
        copy a hive member keeps once the relay sent that item on to its address's inbox; Gone when none does."""
        from scripts.inbox.relay import RELAYED

        for world in self.worlds():
            try:
                item = world.get(item_id)
            except Gone:
                continue
            if item.reason != RELAYED:
                return item
        raise Gone(f"no message {item_id}")

    def find(self, item_id: str, by: str) -> Item | None:
        """The item a tick pass stored the id of, read with ``receiving``, or None once its record is gone from every
        world; by names the pass in the log."""
        try:
            return self.receiving(item_id)
        except Gone:
            print(f"agentihooks inbox: {by} holds message {item_id} whose record is gone; skipped it", file=sys.stderr)
            return None

    def inbox(self, address: str) -> list[Item]:
        item_ids = []
        while True:
            start = len(item_ids)
            page = self.redis.zrange(self.key("address", address), start, start + ROW_BATCH - 1)
            item_ids.extend(page)
            if len(page) < ROW_BATCH:
                return sorted(self._listed(item_ids, address), key=_order)

    def open_items(self, address: str) -> list[Item]:
        return self._still_open(address, self._listed(self._open_ids(address), address))

    def open_items_of(self, addresses: list[str]) -> dict[str, list[Item]]:
        """open_items of each address, read together; only one whose open index is not current is read alone."""
        wanted = list(dict.fromkeys(addresses))
        with self.redis.pipeline(transaction=False) as pipe:
            for address in wanted:
                pipe.sismember(self.key("open-indexed"), address)
                pipe.get(self.key("open-size", address))
                pipe.zcard(self.key("address", address))
                pipe.zrange(self.key("open", address), 0, -1)
            rows = iter(pipe.execute())
        listed: dict[str, list[str]] = {
            address: opened
            if _index_current(indexed, size, total) or not (total or opened)
            else self._open_ids(address)
            for address, indexed, size, total, opened in zip(wanted, rows, rows, rows, rows, strict=True)
        }
        found = {item.id: item for item in self._listed_at({i: a for a, ids in listed.items() for i in ids})}
        return {a: self._still_open(a, [found[i] for i in ids if i in found]) for a, ids in listed.items()}

    def _still_open(self, address: str, items: list[Item]) -> list[Item]:
        closed = [item.id for item in items if item.state in CLOSED]
        if closed:
            self.redis.zrem(self.key("open", address), *closed)
        return sorted((item for item in items if item.state not in CLOSED), key=_order)

    def open_mail(self, receiver: str) -> list[Item]:
        return self._with_seat(receiver, self.open_items)

    def quiet(self, addresses: list[str]) -> set[str]:
        """Addresses whose open index is current and holds nothing, or that have never been sent anything: either
        proves open_items would return []."""
        with self.redis.pipeline(transaction=False) as pipe:
            for address in addresses:
                pipe.sismember(self.key("open-indexed"), address)
                pipe.get(self.key("open-size", address))
                pipe.zcard(self.key("address", address))
                pipe.zcard(self.key("open", address))
            rows = pipe.execute()
        return {
            address
            for address, (indexed, size, total, opened) in zip(addresses, zip(*[iter(rows)] * 4))
            if not opened and (total == 0 or _index_current(indexed, size, total))
        }

    def settled_among(self, names: list[str]) -> set[str]:
        """Those of names whose exit this world settled, with no mail opened at any of them since, asked by name."""
        held = self.redis.smismember(self.key(SETTLED_EXITS), names) if names else []
        return {name for name, found in zip(names, held) if found}

    def _reopen_exit(self, pipe: Any, address: str) -> None:
        """Mail opens at address: an agent's exit there is unsettled again, and the exits sweep reads which. The notes
        end together a day after the first, so those of a swarm no sweep reads go; a full listing finds a lost one."""
        pipe.srem(self.key(SETTLED_EXITS), address)
        if parse(address) or legacy_slug(address):
            pipe.sadd(self.key(REOPENED_EXITS), address)
            pipe.expire(self.key(REOPENED_EXITS), REOPENED_LIFE_S, nx=True)

    def reopened_exits(self) -> set[str]:
        """Agents mail opened at since a sweep last took them."""
        return set(self.redis.smembers(self.key(REOPENED_EXITS)))

    def sweep_notes(self) -> tuple[set[str], dict[str, str]]:
        """``reopened_exits`` and the notices still owed, by the withdrawn item each is about, read together."""
        with self.redis.pipeline(transaction=False) as pipe:
            pipe.smembers(self.key(REOPENED_EXITS))
            pipe.hgetall(self.key(OWED_NOTICES))
            reopened, owed = pipe.execute()
        return set(reopened), owed

    def strike_owed(self, item_id: str) -> None:
        self.redis.hdel(self.key(OWED_NOTICES), item_id)

    def take_reopened(self, names: list[str]) -> None:
        self.redis.srem(self.key(REOPENED_EXITS), *names)

    def mark_exits_settled(self, names: list[str]) -> set[str]:
        """Mark names settled, then clear the mark of any not quiet: mail that opens after the mark clears it too.
        Returns the names that stay marked."""
        if not names:
            return set()
        self.redis.sadd(self.key(SETTLED_EXITS), *names)
        reached = set(names) - self.quiet(names)
        if reached:
            self.redis.srem(self.key(SETTLED_EXITS), *reached)
        return set(names) - reached

    def _open_ids(self, address: str) -> list[str]:
        from scripts.swarm.store_faults import Changed

        with _read_calls(self.world, address, "open_ids"):
            if _index_current(
                self.redis.sismember(self.key("open-indexed"), address),
                self.redis.get(self.key("open-size", address)),
                self.redis.zcard(self.key("address", address)),
            ):
                return self.redis.zrange(self.key("open", address), 0, -1)
            for attempt in range(1, MOVE_ATTEMPTS + 1):
                try:
                    with _read_calls(self.world, address, f"open_index.{attempt}"):
                        return self._index_open(address)
                except Changed:
                    continue
            with _read_calls(self.world, address, "open_fallback"):
                return [item.id for item in self.inbox(address) if item.state not in CLOSED]

    def _index_open(self, address: str) -> list[str]:
        with self.redis.pipeline() as pipe:
            ids, rows = self._watched_rows(pipe, address)
            items, gone = _present(ids, rows)
            opened = {item.id: item.created_at for item in items if item.state not in CLOSED}
            pipe.multi()
            self._stage_drop(pipe, address, gone)
            pipe.delete(self.key("open", address))
            if opened:
                pipe.zadd(self.key("open", address), opened)
            pipe.sadd(self.key("open-indexed"), address)
            pipe.set(self.key("open-size", address), len(ids) - len(gone))
            pipe.execute()
        self._report_gone(address, gone)
        return list(opened)

    def _watched_rows(self, pipe: Any, address: str) -> tuple[list[str], list[dict[str, str]]]:
        """Every id the address index lists and its row, read in pages of ROW_BATCH with each page's item keys
        watched on pipe before its rows are read."""
        index = self.key("address", address)
        pipe.watch(index)
        ids: list[str] = []
        rows: list[dict[str, str]] = []
        while True:
            page = pipe.zrange(index, len(ids), len(ids) + ROW_BATCH - 1)
            if page:
                pipe.watch(*(self.key("item", item_id) for item_id in page))
                rows.extend(self._batch(page))
            ids.extend(page)
            if len(page) < ROW_BATCH:
                return ids, rows

    def _listed(self, item_ids, address):
        return self._listed_at(dict.fromkeys(item_ids, address))

    def _listed_at(self, owners):
        """The items the indexes list, by id to the address whose index lists it; an id whose record is gone is
        dropped from every index of that address."""
        if not owners:
            return []
        items, gone = _present(list(owners), self._rows(owners))
        dangling = {}
        for item_id in gone:
            dangling.setdefault(owners[item_id], []).append(item_id)
        for address, ids in dangling.items():
            self.drop_gone(address, ids)
        return items

    def listed_in(self, index, item_ids):
        """The items an index outside the address indexes lists; an id whose record is gone is dropped from it."""
        items, gone = _present(item_ids, self._rows(item_ids))
        if gone:
            self.redis.zrem(index, *gone)
        _report_dropped(index, gone)
        return items

    def drop_gone(self, address: str, gone: list[str]) -> None:
        """Drop ids whose record is gone from every index of address; a hive leaves them in a store that is not its
        own, which its login may only read."""
        from scripts.hive import scope

        if scope.member() not in ("", self.world):
            return
        self._report_gone(address, gone)
        self._drop_missing(dict.fromkeys(gone, address))

    def _drop_missing(self, owners: dict[str, str]) -> list[str]:
        """Drop each id with no record from every index of the address it maps to; the ids that had none."""
        ids = list(owners)
        return [
            item_id
            for start in range(0, len(ids), ROW_BATCH)
            for item_id in self._drop_batch({key: owners[key] for key in ids[start : start + ROW_BATCH]})
        ]

    def _drop_batch(self, owners: dict[str, str]) -> list[str]:
        """One transaction over the item keys, so an id sent again meanwhile keeps its place in the indexes."""
        from scripts.swarm.store_faults import Changed

        with self.redis.pipeline() as pipe:
            try:
                pipe.watch(*(self.key("item", item_id) for item_id in owners))
                with self.redis.pipeline(transaction=False) as reads:
                    for item_id, address in owners.items():
                        reads.exists(self.key("item", item_id))
                        reads.zscore(self.key("address", address), item_id)
                    rows: list[Any] = reads.execute()
                missing: dict[str, list[str]] = {}
                listed: collections.Counter[str] = collections.Counter()
                for (item_id, address), held, at in zip(owners.items(), rows[::2], rows[1::2]):
                    if not held:
                        missing.setdefault(address, []).append(item_id)
                        listed[address] += at is not None
                pipe.multi()
                for address, ids in missing.items():
                    self._stage_drop(pipe, address, ids, listed[address])
                pipe.execute()
            except Changed:
                return []
        return [item_id for ids in missing.values() for item_id in ids]

    def _rows(self, item_ids):
        item_ids = list(item_ids)
        return [
            row
            for start in range(0, len(item_ids), ROW_BATCH)
            for row in self._batch(item_ids[start : start + ROW_BATCH])
        ]

    def _batch(self, item_ids: list[str]) -> list[dict[str, str]]:
        """The rows of item_ids; after a connection reset the new connection reads them in ramped chunks, because
        the swarm Redis path resets a young connection whose first replies are large."""
        from scripts.swarm.store_faults import StoreGone

        try:
            return self._read_batch(item_ids)
        except StoreGone:
            with _read_calls(self.world, "*", "rows.ramped"):
                return [row for chunk in ramped(item_ids) for row in self._read_batch(chunk)]

    def _read_batch(self, item_ids):
        with self.redis.pipeline(transaction=False) as pipe:
            for item_id in item_ids:
                pipe.hgetall(self.key("item", item_id))
            return pipe.execute()

    def _stage_drop(self, pipe: Any, address: str, gone: list[str], listed: int | None = None) -> None:
        """listed is how many of gone the address index still holds, all of them when not given."""
        if not gone:
            return
        for kind in ("address", "open", "pending"):
            pipe.zrem(self.key(kind, address), *gone)
        if held := len(gone) if listed is None else listed:
            pipe.decrby(self.key("open-size", address), held)

    def _report_gone(self, address: str, gone: list[str]) -> None:
        """Report the ids that were lost, passing over the closed ones whose life ended."""
        lost: list[str] = []
        for start in range(0, len(gone), ROW_BATCH):
            batch = gone[start : start + ROW_BATCH]
            with self.redis.pipeline(transaction=False) as pipe:
                for item_id in batch:
                    pipe.zscore(self.key(ENDING), _ending(item_id, address))
                lost += [item_id for item_id, ends in zip(batch, pipe.execute()) if ends is None]
        _report_dropped(self.key("address", address), lost)

    def mailbox(self, me: str) -> list[Item]:
        return self._with_seat(me, self.inbox)

    def mailbox_across(self, address: str, stores: list["InboxStore"]) -> list[Item]:
        """address's items in stores, one per id with the earlier store winning, without the copies passed on. The
        controller's store is first in stores and read last: the relay writes an item there before it withdraws the
        copy, so an item passed on meanwhile is found."""
        from scripts.inbox.relay import RELAYED

        items: dict[str, Item] = {}
        for held in reversed(stores):
            items.update((item.id, item) for item in held.mailbox(address) if item.reason != RELAYED)
        return sorted(items.values(), key=_order)

    def unsettled(self, receiver: str, before: int) -> list[Item]:
        return [
            item
            for item in self._with_seat(receiver, lambda address: self._due_open(address, before))
            if not item.fyi and item.state in ("read", "confirmed") and item.updated_at <= before
        ]

    def _due_open(self, address, before):
        with self.redis.pipeline() as pipe:
            pipe.sismember(self.key("open-indexed"), address)
            pipe.get(self.key("open-size", address))
            pipe.zcard(self.key("address", address))
            pipe.zrangebyscore(self.key("open", address), "-inf", before)
            indexed, size, total, ids = pipe.execute()
        if not _index_current(indexed, size, total):
            self._index_open(address)
            ids = self.redis.zrangebyscore(self.key("open", address), "-inf", before)
        return self._listed(ids, address)

    def pending_mail(self, me):
        return self._with_seat(me, self.pending_items)

    def reached(self, names: list[str]) -> dict[str, list[str]]:
        """The addresses whose mail each of ``names`` receives, the same in every world: its current name, the
        aliases of that name and the seat it holds and has not left. One read of each kind serves all names."""
        from scripts.swarm.store_faults import Changed

        if not names:
            return {}
        asked = [("alias", name) for name in dict.fromkeys(names)]
        for _ in range(MOVE_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    before = self.names.revisions(*asked)
                    reader = self._watching(pipe, asked)
                    current = self.names.resolve_many(names)
                    owners = list(dict.fromkeys(current.values()))
                    owned = [("aliases-of", owner) for owner in owners]
                    before += self.names.revisions(*owned)
                    self._watching(pipe, owned)
                    aliases = self.names.aliases_each(owners)
                    seats = self.seats.kept_by(owners)
                    if self.names.revisions(*asked, *owned) != before:
                        continue
                    self._unmoved(reader)
                    break
                except Changed:
                    continue
        else:
            raise InboxError(f"aliases for {len(names)} names changed meanwhile")
        return {name: [me, *aliases[me], *filter(None, [seats[me]])] for name, me in current.items()}

    def _watching(self, pipe: Any, pairs: list[tuple[str, str]]) -> Any:
        """``pipe``, watching the keys of ``pairs`` of the name registry; None on the bus, where it has none and their
        store revisions tell that they moved."""
        watched = list(dict.fromkeys(key for pair in pairs for key in self.names.watched(*pair)))
        if not watched:
            return None
        pipe.watch(*watched)
        return pipe

    @staticmethod
    def _unmoved(reader: Any) -> None:
        """Raise Changed when a key ``reader`` watches moved since; nothing without one."""
        if reader is not None:
            reader.multi()
            reader.ping()
            reader.execute()

    def pending_mail_of(self, reached: dict[str, list[str]]) -> dict[str, list[Item]]:
        """``pending_mail`` of each name in this world, read together from the addresses ``reached`` gives it."""
        pending = self._pending_at(list(dict.fromkeys(address for found in reached.values() for address in found)))
        owners = {item_id: address for address, ids in pending.items() for item_id in ids}
        items: dict[str, Item] = {item.id: item for item in self._listed_at(owners)}
        return {
            name: sorted(
                (items[item_id] for item_id in {i for address in found for i in pending[address]} if item_id in items),
                key=_order,
            )
            for name, found in reached.items()
        }

    def _with_seat(self, me: str, read: Callable[[str], list["Item"]]) -> list["Item"]:
        from scripts.swarm.store_faults import Changed

        original = me
        for _ in range(MOVE_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    before = self.names.revisions(("alias", original))
                    reader = self._watching(pipe, [("alias", original)])
                    me = self.names.resolve(original, reader)
                    self._watching(pipe, [("aliases-of", me)])
                    aliases, listed = self.names.aliases_at(me, reader)
                    addresses = [me, *aliases]
                    seat = self.seats.seat_of(me, reader)
                    if self.names.revisions(("alias", original), ("aliases-of", me)) != before + listed:
                        continue
                    self._unmoved(reader)
                    break
                except Changed:
                    continue
        else:
            raise InboxError(f"aliases for {original} changed meanwhile")
        if seat and not self.seats.left(me, seat):
            addresses.append(seat)
        items = [item for address in addresses for item in read(address)]
        return sorted({item.id: item for item in items}.values(), key=_order)

    def acts_for(self, by: str, address: str, pipe: Any = None) -> bool:
        by, address = self.names.resolve(by, pipe), self.names.resolve(address, pipe)
        if by == address:
            return True
        if not is_seat(address):
            return False
        held = self.seats.watch(pipe, address) if pipe is not None else self.seats.occupant(address)
        return self.names.resolve(held.occupant, pipe) == by

    def reached_through_pool(self, item: Item, replier: str) -> bool:
        """Whether item reached replier through the master pool: it still sits at the seat that claimed it from the
        pool and replier acts for that seat."""
        holder = self.redis.hget(self.key("item", item.id), POOL_HOLDER)
        return holder == item.address and self.acts_for(replier, item.address)

    def history(self, item_id):
        return [json.loads(entry) for entry in self.redis.lrange(self.key("history", item_id), 0, -1)]

    def histories(self, item_ids: list[str]) -> dict[str, list[dict]]:
        found: dict[str, list[dict]] = {}
        for start in range(0, len(item_ids), ROW_BATCH):
            batch = item_ids[start : start + ROW_BATCH]
            with self.redis.pipeline(transaction=False) as pipe:
                for item_id in batch:
                    pipe.lrange(self.key("history", item_id), 0, -1)
                rows = pipe.execute()
            found |= {item_id: [json.loads(entry) for entry in row] for item_id, row in zip(batch, rows)}
        return found

    def keys_at(self, addresses: list[str]) -> tuple[list[str], dict[str, list[str]]]:
        """The keys of the given addresses, their items and their histories, their receipts journals, and those
        addresses' memberships in the shared waiting, indexed, reopened exits and wake sets, read by name with no scan."""
        keys, wake_ids = [], []
        wake = self.key("wake-outbox")
        for address in addresses:
            ids = self.redis.zrange(self.key("address", address), 0, -1)
            waiting = self.redis.smismember(wake, ids) if ids else []
            wake_ids.extend(item_id for item_id, held in zip(ids, waiting) if held)
            keys += [self.key(kind, address) for kind in ("address", "pending", "open", "open-size", "sequence")]
            keys += [self.key(kind, item_id) for item_id in ids for kind in ("item", "history")]
            keys += [key for key in (self.key("entry", item_id) for item_id in ids) if self.redis.exists(key)]
            keys += self.pool.keys_of(address) + self._journal_keys(address)
        members = {
            self.key(shared): [a for a in addresses if self.redis.sismember(self.key(shared), a)]
            for shared in ("waiting", "indexed", "open-indexed", REOPENED_EXITS)
        }
        members[wake] = wake_ids
        return keys, {key: found for key, found in members.items() if found}

    def _journal_keys(self, address: str) -> list[str]:
        """The receipts journal of address: its open deliveries, their records and reservations, and its seen marks."""
        redis = self.redis
        keys = [self.key("deliveries", address), self.key("seen", address)]
        for delivery_id in redis.smembers(self.key("deliveries", address)):
            record: dict[str, str] = redis.hgetall(self.key("delivery", delivery_id))
            keys += [self.key("delivery", delivery_id), self.key("reservation", record["item"])]
            if record["ref"]:
                keys.append(self.key("ref-reservation", address, record["ref"]))
        return [key for key in keys if redis.exists(key)]

    def read(self, item_id, reader):
        return self._move(item_id, reader, lambda item: (item.address,), "read", "")

    def handoff_target(self, kind: str, detail: str) -> str:
        """The seat a handoff close delivers to: the seat its detail names, or that of the master session it names; ''
        for any other address or kind."""
        from scripts.swarm_v2 import slave_seats

        if kind != "handoff":
            return ""
        address = handoff_address(detail)
        return address if is_seat(address) else slave_seats.master_seat(self.redis, self.names.resolve(address))

    def close(
        self,
        item_id: str,
        closer: str,
        kind: str,
        detail: str = "",
        only_from: tuple[str, ...] | None = None,
        *,
        handoff_id: str = "",
    ) -> Item | None:
        state, reason = close_reason(kind, detail)
        if seat := self.handoff_target(kind, detail):
            handoff = _Handoff(seat, handoff_id)
            return self._move(item_id, closer, self._closers, state, reason, only_from, handoff)
        return self._move(item_id, closer, self._closers, state, reason, only_from)

    def _closers(self, item: Item) -> tuple[str, str, str]:
        return item.address, item.sender, master_of(item.address, self.names)

    def _handoff_task(self, pipe: Any, by: str, address: str) -> tuple[str, "Crossing | None"] | None:
        from scripts.inbox import links
        from scripts.inbox.pool import unlaunched
        from scripts.swarm.store import MASTER, RedisStore
        from scripts.swarm_v2 import master_fence, masters

        occupant = self.seats.watch_receiver(pipe, address)
        if not occupant:
            return None
        slug = address.split("@", 1)[1]
        swarm = RedisStore(self.redis)
        pipe.watch(
            swarm.key(slug, "agents"),
            swarm.key(slug, "config"),
            masters.MasterSeats(self.redis).key(slug),
            swarm.key(slug, "master-retire-requests"),
        )
        receiver = next(
            (agent for agent in swarm.agents(slug) if agent.name == occupant and agent.seat == address), None
        )
        if receiver is None or receiver.state in (*masters.GONE, "ended") or unlaunched(receiver):
            return None
        if receiver.lane == MASTER and self.pool.empty(slug, address):
            return None
        links.check_send(self, by, address)
        crossing = master_fence.check_send(self, by, address)
        return "" if receiver.task == MASTER else receiver.task, crossing

    def settle(self, item_id: str, closer: str, kind: str, detail: str = "") -> Item | None:
        """None once another path closed the item or its record is gone."""
        try:
            return self.close(item_id, closer, kind, detail, OPEN)
        except Gone:
            return None

    def settle_at(self, address: str, item_id: str, closer: str, detail: str) -> Item | None:
        """``settle`` an item as done while it is still at address; None once it moved."""

        def closers(item: Item) -> tuple[str, ...]:
            if item.address != address:
                raise Gone(f"message {item_id} left {address}")
            return self._closers(item)

        try:
            return self._move(item_id, closer, closers, *close_reason("done", detail), OPEN)
        except Gone:
            return None

    def settle_everywhere(self, item_id: str, closer: str, kind: str, detail: str = "") -> Item | None:
        """``settle`` the item in whichever of worlds() holds it; None when no world closed it."""
        closed = [world.settle(item_id, closer, kind, detail) for world in self.worlds()]
        return next((item for item in closed if item), None)

    def withdraw(
        self,
        item_id: str,
        by: str,
        reason: str,
        expected_address: str = "",
        expected_receiver: str | None = "",
        *,
        owed: str = "",
    ) -> Item | None:
        """owed is the text of the notice its sender is told, recorded with the withdrawal until it is sent."""
        return self.redirect(item_id, by, "", reason, expected_address, expected_receiver, owed=owed)

    def redirect(
        self,
        item_id: str,
        by: str,
        address: str,
        reason: str,
        expected_address: str = "",
        expected_receiver: str | None = "",
        *,
        owed: str = "",
    ) -> Item | None:
        """Return an open item to pending at another address; a swarm step, so no actor check."""
        from scripts.swarm.store_faults import Changed

        for _ in range(MOVE_ATTEMPTS):
            try:
                return self._try_redirect(item_id, by, address, reason, expected_address, expected_receiver, owed)
            except Changed:
                continue
        raise Moved(f"message {item_id} changed meanwhile; run the command again")

    def _try_redirect(
        self,
        item_id: str,
        by: str,
        address: str,
        reason: str,
        expected_address: str,
        expected_receiver: str | None,
        owed: str,
    ) -> Item | None:
        key = self.key("item", item_id)
        with self.redis.pipeline() as pipe:
            pipe.watch(key)
            item = _item(pipe.hgetall(key), item_id)
            if item.state in CLOSED or (expected_address and item.address != expected_address):
                return None
            if expected_receiver is None and item.state != "pending":
                return None
            if expected_receiver:
                history = self.key("history", item_id)
                pipe.watch(history)
                entries = [json.loads(entry) for entry in pipe.lrange(history, 0, -1)]
                if last_taker(entries) != expected_receiver:
                    return None
            return self._redirect_open(pipe, item, by, address, reason, owed=owed)

    def _redirect_open(
        self, pipe: Any, item: Item, by: str, address: str, reason: str, receipt: str = "", *, owed: str = ""
    ) -> Item:
        dest = self.home_store(address)
        key = self.key("item", item.id)
        last = self.last_pending(pipe, item)
        pooled = self.pool.holds(pipe, item)
        moved = replace(
            item,
            address=address or item.address,
            state="pending" if address else "cancelled",
            updated_at=now_ms(),
            reason=reason,
        )
        transition = _entry(moved.state, by, reason, moved.updated_at, handoff_id=receipt)
        if dest is not self:
            return self._relocate(pipe, item, moved, dest, transition, last, pooled)
        pipe.multi()
        pipe.hset(key, mapping=_fields(moved))
        if moved.address != item.address:
            pipe.hdel(key, POOL_HOLDER, POOL_SKIP)
        if pooled:
            self.pool.stage_remove(pipe, item)
        if moved.state in CLOSED or moved.address != item.address:
            pipe.zrem(self.key("open", item.address), item.id)
        pipe.zrem(self.key("delivered"), item.id)
        pipe.zrem(self.key("pending", item.address), item.id)
        if last:
            pipe.srem(self.key("waiting"), item.address)
        if address:
            self.stage_pending(pipe, item, address)
        if owed:
            pipe.hset(self.key(OWED_NOTICES), item.id, owed)
        pipe.rpush(self.key("history", item.id), transition)
        if moved.state in CLOSED:
            self.stage_end(pipe, moved.id, moved.address)
            self.note_closed(pipe, moved.id, moved.address)
        pipe.execute()
        return moved

    def home_store(self, address: str) -> "InboxStore":
        """The inbox a send to address writes: this one, or on the controller the hive member's that holds it."""
        from scripts.hive import scope

        if not address or scope.member():
            return self
        home = self.home(address)
        return self if home == self.world else InboxStore(self.redis, persist=self.persist, world=home)

    def _relocate(
        self, pipe: Any, item: Item, moved: Item, dest: "InboxStore", transition: str, last: bool, pooled: bool
    ) -> Item:
        """Move item out of this inbox into dest's, pending at moved.address with its history."""
        history, entry = self.key("history", item.id), self.key("entry", item.id)
        pipe.watch(history, entry)
        entries, about = pipe.lrange(history, 0, -1), pipe.get(entry)
        unsent = pipe.sismember(self.key("wake-outbox"), item.id)
        moved = replace(moved, sequence=pipe.incr(dest.key("sequence", moved.address)))
        pipe.multi()
        if pooled:
            self.pool.stage_remove(pipe, item)
        if unsent:
            pipe.srem(self.key("wake-outbox"), item.id)
            pipe.sadd(dest.key("wake-outbox"), item.id)
        pipe.delete(self.key("item", item.id), history, entry)
        for index in ("address", "open", "pending"):
            pipe.zrem(self.key(index, item.address), item.id)
        pipe.zrem(self.key("delivered"), item.id)
        pipe.decr(self.key("open-size", item.address))
        if last:
            pipe.srem(self.key("waiting"), item.address)
        pipe.hset(dest.key("item", item.id), mapping=_fields(moved))
        pipe.rpush(dest.key("history", item.id), *entries, transition)
        if about:
            pipe.set(dest.key("entry", item.id), about)
        dest.stage_keep(pipe, moved.id, moved.address)
        pipe.zadd(dest.key("address", moved.address), {item.id: item.created_at})
        pipe.zadd(dest.key("open", moved.address), {item.id: item.created_at})
        dest._reopen_exit(pipe, moved.address)
        pipe.incr(dest.key("open-size", moved.address))
        pipe.zadd(dest.key("pending", moved.address), {item.id: item.created_at})
        pipe.sadd(dest.key("waiting"), moved.address)
        if dest.persist is not None:
            dest.persist(pipe)
        pipe.publish(NOTIFY, moved.address)
        pipe.execute()
        return moved

    def move_world(self, item_id: str, target: "InboxStore", by: str, reason: str) -> Item | None:
        """Move an open item, its history and ledger entry into target's world, pending at the same address."""
        from scripts.swarm.store_faults import Changed

        for _ in range(MOVE_ATTEMPTS):
            try:
                return self._try_move_world(item_id, target, by, reason)
            except Changed:
                continue
        raise Moved(f"message {item_id} changed meanwhile; run the command again")

    def _try_move_world(self, item_id: str, target: "InboxStore", by: str, reason: str) -> Item | None:
        from scripts.inbox.relay import RELAYED

        key, history = self.key("item", item_id), self.key("history", item_id)
        target_key = target.key("item", item_id)
        with self.redis.pipeline() as pipe:
            pipe.watch(key, history, self.key("entry", item_id), target_key)
            item = _item(pipe.hgetall(key), item_id)
            if item.state in CLOSED:
                return None
            received = pipe.hgetall(target_key)
            if received and received.get("reason") != RELAYED and target.prefix != self.prefix:
                self._finish_move(pipe, item, by, "cancelled", RELAYED)
                return _item(received, item_id)
            entries = pipe.lrange(history, 0, -1)
            entry = pipe.get(self.key("entry", item_id))
            last = self.last_pending(pipe, item)
            moved = replace(item, state="pending", updated_at=now_ms(), reason=reason)
            pipe.multi()
            pipe.delete(key, history, self.key("entry", item_id))
            pipe.srem(self.key("wake-outbox"), item_id)
            pipe.sadd(target.key("wake-outbox"), item_id)
            pipe.zrem(self.key("address", item.address), item_id)
            pipe.zrem(self.key("open", item.address), item_id)
            pipe.decr(self.key("open-size", item.address))
            pipe.zrem(self.key("pending", item.address), item_id)
            pipe.zrem(self.key("delivered"), item_id)
            if last:
                pipe.srem(self.key("waiting"), item.address)
            pipe.hset(target_key, mapping=_fields(moved))
            pipe.rpush(target.key("history", item_id), *entries, _entry("pending", by, reason, moved.updated_at))
            if entry:
                pipe.set(target.key("entry", item_id), entry)
            target.stage_keep(pipe, moved.id, moved.address)
            pipe.zadd(target.key("address", item.address), {item_id: item.created_at})
            pipe.zadd(target.key("open", item.address), {item_id: item.created_at})
            target._reopen_exit(pipe, item.address)
            pipe.incr(target.key("open-size", item.address))
            pipe.zadd(target.key("pending", item.address), {item_id: item.created_at})
            pipe.sadd(target.key("waiting"), item.address)
            if target.persist is not None:
                target.persist(pipe)
            pipe.publish(NOTIFY, item.address)
            pipe.execute()
            return moved

    def _move_address(self, pipe, item, address):
        """pipe is in MULTI: move item's address and open entries, and the open counts, to address."""
        pipe.zrem(self.key("address", item.address), item.id)
        pipe.zadd(self.key("address", address), {item.id: item.created_at})
        pipe.zadd(self.key("open", address), {item.id: item.created_at})
        self._reopen_exit(pipe, address)
        if address != item.address:
            pipe.zrem(self.key("open", item.address), item.id)
            pipe.decr(self.key("open-size", item.address))
            pipe.incr(self.key("open-size", address))

    def stage_pending(self, pipe, item, address):
        """pipe is in MULTI: index item pending at address, moving its address entry and open count there."""
        self._move_address(pipe, item, address)
        pipe.zadd(self.key("pending", address), {item.id: item.created_at})
        pipe.sadd(self.key("waiting"), address)
        pipe.publish(NOTIFY, address)

    def stage_claim(self, pipe, item, address, by):
        """pipe is in MULTI: hand a pool item to the master seat at address, pending there, its holder recorded."""
        reason = f"claimed from the master pool by {address}"
        moved = replace(item, address=address, updated_at=now_ms(), reason=reason)
        key = self.key("item", item.id)
        pipe.hset(key, mapping={**_fields(moved), POOL_HOLDER: address})
        pipe.hdel(key, POOL_SKIP)
        self.stage_pending(pipe, item, address)
        pipe.rpush(self.key("history", item.id), _entry("pending", by, reason, moved.updated_at))
        return moved

    def _stage_pool_return(self, pipe, item, moved, holder):
        """pipe is in MULTI: unsettled work waits in the pool again, passing its previous holder over."""
        front = master_of(item.address)
        back = replace(moved, address=front)
        key = self.key("item", item.id)
        pipe.hset(key, mapping={**_fields(back), POOL_SKIP: holder})
        pipe.hdel(key, POOL_HOLDER)
        pipe.zrem(self.key("pending", item.address), item.id)
        self._move_address(pipe, item, front)
        self.pool.stage_add(pipe, back)
        return back

    def return_to_pool(self, item_id: str, holder: str, expected_receiver: str = "") -> Item | None:
        """Return unsettled pool work still held by this seat and, when given, the departing receiver."""
        from scripts.swarm.store_faults import Changed

        key = self.key("item", item_id)
        with self.redis.pipeline() as pipe:
            try:
                pipe.watch(key)
                raw = pipe.hgetall(key)
                if not raw or raw["state"] in CLOSED or (raw["address"], raw.get(POOL_HOLDER)) != (holder, holder):
                    return None
                if raw["state"] != "pending" and not expected_receiver and not self.pool.reclaimable(pipe, holder):
                    return None
                if expected_receiver:
                    history = self.key("history", item_id)
                    pipe.watch(history)
                    entries = [json.loads(entry) for entry in pipe.lrange(history, 0, -1)]
                    if last_taker(entries) != expected_receiver:
                        return None
                item = _item(raw, item_id)
                moved = replace(item, state="pending", delivery_session="", updated_at=now_ms(), reason=RECLAIMED)
                pipe.multi()
                moved = self._stage_pool_return(pipe, item, moved, holder)
                pipe.zrem(self.key("delivered"), item_id)
                pipe.rpush(self.key("history", item_id), _entry("pending", REDELIVERER, RECLAIMED, moved.updated_at))
                pipe.execute()
                return moved
            except Changed:
                return None

    def front_door_of(self, sender: str) -> tuple[str, bool]:
        """The seat that acts as front door of sender's swarm, '' outside a swarm, and whether sender holds it: only its
        holder writes to the operator."""
        from scripts.swarm_v2 import stand_in

        sender = self.names.resolve(sender)
        home = master_of(sender, self.names)
        door = stand_in.acting_seat(self.redis, home.partition("@")[2]) if home else ""
        held = sender if is_seat(sender) else self.seats.seat_of(sender)
        return door, bool(door) and held == door

    def _refer(self, item: "Item", replier: str, door: str, text: str, fyi: bool, answer_id: str) -> "Item":
        """Only the front door answers the operator: another agent's answer and his item go to it."""
        try:
            answer = self.send(replier, door, text, ref=item.id, fyi=fyi, item_id=answer_id)
        except DuplicateItem:
            answer = self.locate_anywhere(answer_id)
        if item.address != door:
            self.redirect(item.id, replier, door, f"handed to {door}: only the front door answers the operator")
        return answer

    def _taken_over(self, item: "Item", replier: str, door: str) -> bool:
        """Whether the item of the operator moved from replier, the old front door, to the seat that acts for it."""
        return item.sender == OPERATOR and item.address == door and self.acts_for(replier, master_of(door))

    def _to_asker(self, item: "Item") -> tuple["InboxStore", str]:
        """The store that sends the answer to item, and its address: an answer to a master's own message, no cron of
        its, keeps the seat of that master, outside the slave reroute and the master pool; any other answer to a master
        that left its seat goes by that seat."""
        from scripts.swarm_v2 import slave_seats

        sender = self.names.resolve(item.sender)
        seat = "" if item.scheduler_cron else slave_seats.asking_seat(self.redis, sender)
        if not seat or self.pool.rerouted(seat, seat)[1] != seat:
            left = self.seats.recipient(sender) == sender
            return self, (left and slave_seats.master_seat(self.redis, sender)) or item.sender
        keeps = InboxStore(
            self.redis, persist=self.persist, world=self.world, scheduler_cron=self.scheduler_cron, keep_seat=True
        )
        return keeps, seat

    def reply(self, item_id: str, replier: str, text: str, fyi: bool = False, answer_id: str = "") -> Item:
        from scripts.swarm.store_faults import Changed

        item = self.get(item_id)
        replier = self.names.resolve(replier)
        door, holds = self.front_door_of(replier)
        if not self.acts_for(replier, item.address) and not self._taken_over(item, replier, door):
            raise InboxError(f"message {item_id} belongs to {item.address}, not {replier}")
        if not text.strip():
            raise InboxError("a reply needs text")
        if item.sender == OPERATOR and door and not holds:
            if item.state in CLOSED:
                raise InboxError(f"message {item_id} is closed: {item.reason}")
            return self._refer(item, replier, door, text, fyi, answer_id)
        key = self.key("item", item_id)
        field = f"reply:{replier}"
        legacy = answer_id and (item.state, item.reason) == close_reason("done", replied(answer_id))
        if item.state in CLOSED and not self.redis.hexists(key, field) and not legacy:
            raise InboxError(f"message {item_id} is closed: {item.reason}")
        reply_id = self._reply_slot(item_id, replier, answer_id)
        if entry := self.entry_of(item_id):
            self.about(reply_id, entry)
        try:
            outbox, asker = self._to_asker(item)
            answer = outbox.send(replier, asker, text, ref=item_id, fyi=fyi, item_id=reply_id)
        except (DuplicateItem, Changed):
            answer = self.locate_anywhere(reply_id)
            legacy_recipient = not answer.ref and (
                legacy or self.names.resolve(answer.address) == self.names.resolve(item.sender)
            )
            if (self.names.resolve(answer.sender), answer.text, answer.fyi) != (replier, text, fyi) or not (
                answer.ref == item_id or legacy_recipient
            ):
                raise InboxError("a reply retry must keep its sender, recipient, text and informational flag") from None
        self._close_reply(item_id, replier, answer.id, answer_id)
        return answer

    def _reply_slot(self, item_id: str, replier: str, answer_id: str) -> str:
        """The answer id a reply sends under: a slot holding a refused answer is reopened for a fresh reply, and a
        replay of the refused answer, or a slot its item no longer closes with, is refused."""
        field = f"reply:{replier}"
        reply_id = self._slot(item_id, field, answer_id)
        state, reason = self.redis.hmget(self.key("item", reply_id), "state", "reason")
        if state != "cancelled":
            return reply_id
        ledger_refused = str(reason).startswith(LEDGER_REFUSAL)
        if (
            answer_id == reply_id
            or not ledger_refused
            or self.reopen(self.get(reply_id), replier, ANSWER_REFUSED) is None
        ):
            raise InboxError(f"answer {reply_id} to message {item_id} was refused")
        return self._slot(item_id, field, answer_id)

    def _slot(self, item_id: str, field: str, answer_id: str) -> str:
        """The answer id item_id holds under field, set when it had none; an item that ended meanwhile is left gone."""
        key = self.key("item", item_id)
        self.redis.hsetnx(key, field, answer_id or new_item_id())
        reply_id, state = self.redis.hmget(key, field, "state")
        if state is None:
            self.redis.delete(key)
            raise Gone(f"no message {item_id}")
        return str(reply_id)

    def _close_reply(self, item_id, replier, reply_id, operation_id):
        item = self.get(item_id)
        expected = close_reason("done", replied(reply_id))
        if (item.state, item.reason) == expected:
            if operation_id == reply_id:
                raise DuplicateItem(f"message {item_id} was already answered with message {reply_id}")
            return
        try:
            self.close(item_id, replier, "done", replied(reply_id))
        except InboxError:
            item = self.get(item_id)
            if (item.state, item.reason) != expected:
                raise

    def reopen(self, answer, by, reason):
        """Open the item a refused answer closed, with its answer slot cleared so the next reply is a new message."""
        from scripts.swarm.store_faults import Changed

        for _ in range(MOVE_ATTEMPTS):
            try:
                return self._try_reopen(answer, by, reason)
            except Changed:
                continue
        raise Contended(f"message {answer.ref} changed meanwhile; run the command again")

    def _try_reopen(self, answer, by, reason):
        key = self.key("item", answer.ref)
        with self.redis.pipeline() as pipe:
            pipe.watch(key)
            raw = pipe.hgetall(key)
            if not raw:
                return None
            item = _item(raw, answer.ref)
            if (item.state, item.reason) != close_reason("done", replied(answer.id)):
                return None
            moved = replace(item, state="read", updated_at=now_ms(), reason=reason)
            pipe.multi()
            pipe.hset(key, mapping=_fields(moved))
            pipe.hdel(key, f"reply:{answer.sender}")
            pipe.zadd(self.key("open", item.address), {item.id: item.created_at})
            self._reopen_exit(pipe, item.address)
            pipe.rpush(self.key("history", item.id), _entry("read", by, reason, moved.updated_at))
            self.stage_keep(pipe, moved.id, moved.address)
            pipe.publish(NOTIFY, item.address)
            pipe.execute()
            return moved

    def about(self, item_id, entry):
        """Name the ledger entry an item is about, before the item is written."""
        self.redis.set(self.key("entry", item_id), entry)

    def entry_of(self, item_id):
        return self.redis.get(self.key("entry", item_id)) or ""

    def deliver(self, item_id, receiver):
        try:
            return self._move(item_id, receiver, lambda item: (item.address,), "delivered", "", only_from=("pending",))
        except InboxError:
            return None

    def confirm(self, item_id, receiver):
        return self._move(
            item_id, receiver, lambda item: (item.address,), "confirmed", "", only_from=("delivered", "read")
        )

    def confirm_shown(self, receiver, before):
        """Confirm every item delivered to receiver before this hook event began: the session lived past it."""
        receiver = self.names.resolve(receiver)
        confirmed = []
        if not self.session_id:
            return confirmed
        for item_id in self.redis.zrangebyscore(self.key("delivered"), "-inf", before - 1):
            if self.names.resolve(self._delivered_to(item_id)) != receiver:
                continue
            listed = self.listed_in(self.key("delivered"), [item_id])
            if not listed:
                continue
            try:
                if listed[0].delivery_session != self.session_id:
                    self.requeue(item_id, receiver, "receiving session changed", before=before - 1)
                    continue
                item = self.confirm(item_id, receiver)
            except InboxError:
                continue
            if item is not None:
                confirmed.append(item)
        return confirmed

    def _delivered_to(self, item_id):
        return next((e["by"] for e in reversed(self.history(item_id)) if e.get("state") == "delivered"), "")

    def redeliver(self, now: int, window: int) -> list[Item]:
        """Return each item delivered at least window ms ago and never confirmed to pending, for the next claim, and
        sweep the closed items whose life ended out of the indexes."""
        cutoff = now - window
        with self.redis.pipeline() as pipe:
            pipe.exists(self.key("delivered", "built"))
            pipe.zrangebyscore(self.key("delivered"), "-inf", cutoff)
            pipe.get(self.key(ENDING, "after"))
            built, stale, after = pipe.execute()
        if now >= int(after or 0):
            self._sweep_ended(now)
        if not built:
            self._build_delivered(cutoff)
        moved = [item for item_id in stale if (item := self.requeue(item_id, REDELIVERER, REDELIVERED, cutoff))]
        self.pool.distribute_all()
        return moved

    def oldest_delivered(self) -> int:
        """When the item that falls due for redelivery first was delivered, 0 when none is."""
        first: list[tuple[str, float]] = self.redis.zrange(self.key("delivered"), 0, 0, withscores=True)
        return int(first[0][1]) if first else 0

    def _build_delivered(self, since):
        """Index the items a store without the delivered index left delivered after since; older ones stay as they are."""
        prefix = self.key("item", "")
        for key in self.redis.scan_iter(match=prefix + "*"):
            state, updated_at = self.redis.hmget(key, "state", "updated_at")
            if state == "delivered" and int(updated_at) > since:
                self.redis.zadd(self.key("delivered"), {key[len(prefix) :]: int(updated_at)})
        self.redis.set(self.key("delivered", "built"), 1)

    def requeue(self, item_id, by, reason, before=None):
        """Return a delivered item to pending; None once it moved on, or was delivered again after before."""
        from scripts.swarm.store_faults import Changed

        for _ in range(MOVE_ATTEMPTS):
            try:
                return self._try_requeue(item_id, by, reason, before)
            except Changed:
                continue
        raise InboxError(f"message {item_id} changed meanwhile; run the command again")

    def _try_requeue(self, item_id, by, reason, before):
        key = self.key("item", item_id)
        with self.redis.pipeline() as pipe:
            pipe.watch(key)
            raw = pipe.hgetall(key)
            if raw and raw["state"] == "delivered" and before is not None and int(raw["updated_at"]) > before:
                return None
            pooled = self.pool.takes_back(raw.get(POOL_HOLDER))
            pipe.multi()
            pipe.zrem(self.key("delivered"), item_id)
            if not raw or raw["state"] != "delivered":
                pipe.execute()
                if not raw:
                    _report_dropped(self.key("delivered"), [item_id])
                return None
            item = _item(raw, item_id)
            moved = replace(item, state="pending", updated_at=now_ms(), reason=reason)
            if pooled:
                moved = self._stage_pool_return(pipe, item, moved, raw[POOL_HOLDER])
            else:
                pipe.hset(key, mapping=_fields(moved))
                pipe.zadd(self.key("pending", item.address), {item_id: item.created_at})
                pipe.sadd(self.key("waiting"), item.address)
                pipe.publish(NOTIFY, item.address)
            pipe.rpush(self.key("history", item_id), _entry("pending", by, reason, moved.updated_at))
            pipe.execute()
            return moved

    def pending(self) -> list[Item]:
        if not self.redis.exists(self.key("waiting", "built")):
            self._build_waiting()
        owners = {}
        for address, pending in self._pending_at(sorted(self.redis.smembers(self.key("waiting")))).items():
            for item_id in pending:
                owners.setdefault(item_id, address)
        return sorted((item for item in self._listed_at(owners) if item.state == "pending"), key=_order)

    def _pending_at(self, addresses: list[str]) -> dict[str, list[str]]:
        """The ids pending at each of ``addresses``, read together; only an address that holds mail and was never
        indexed is back filled, on its own."""
        if not addresses:
            return {}
        with self.redis.pipeline(transaction=False) as pipe:
            for address in addresses:
                pipe.sismember(self.key("indexed"), address)
                pipe.zcard(self.key("address", address))
                pipe.zrange(self.key("pending", address), 0, -1)
            rows = iter(pipe.execute())
        return {
            address: self._back_fill(address) if held and not indexed else ids
            for address, indexed, held, ids in zip(addresses, rows, rows, rows)
        }

    def pending_items(self, address: str) -> list[Item]:
        return sorted(
            (
                item
                for item in self._listed(self._pending_ids(address), address)
                if item.state == "pending" and item.address == address
            ),
            key=_order,
        )

    def _pending_ids(self, address):
        if self.redis.sismember(self.key("indexed"), address):
            return self.redis.zrange(self.key("pending", address), 0, -1)
        return self._back_fill(address)

    def _build_waiting(self):
        prefix = self.key("address", "")
        for key in self.redis.scan_iter(match=prefix + "*"):
            address = key[len(prefix) :]
            self._pending_ids(address)
            self._mark_waiting(address)
        self.redis.set(self.key("waiting", "built"), 1)

    def _mark_waiting(self, address):
        from scripts.swarm.store_faults import Changed

        pending = self.key("pending", address)
        for _ in range(MOVE_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    pipe.watch(pending)
                    if not pipe.zcard(pending):
                        return
                    pipe.multi()
                    pipe.sadd(self.key("waiting"), address)
                    pipe.execute()
                    return
                except Changed:
                    continue
        self.redis.sadd(self.key("waiting"), address)

    def _back_fill(self, address):
        from scripts.swarm.store_faults import Changed

        for _ in range(MOVE_ATTEMPTS):
            try:
                return self._try_back_fill(address)
            except Changed:
                continue
        return [item.id for item in self.inbox(address) if item.state == "pending"]

    def _try_back_fill(self, address: str) -> list[str]:
        with self.redis.pipeline() as pipe:
            ids, rows = self._watched_rows(pipe, address)
            items, gone = _present(ids, rows)
            pooled = self.pool.waiting(pipe, address)
            pending = {item.id: item.created_at for item in items if item.state == "pending" and item.id not in pooled}
            pipe.multi()
            self._stage_drop(pipe, address, gone)
            if pending:
                pipe.zadd(self.key("pending", address), pending)
                pipe.sadd(self.key("waiting"), address)
            pipe.sadd(self.key("indexed"), address)
            pipe.execute()
        self._report_gone(address, gone)
        return list(pending)

    def note(self, item_id, event, by, detail, at, held=None):
        """held=(seat address, generation): write nothing and return False once that seat has a new occupant."""
        from scripts.swarm.store_faults import Changed

        entry = json.dumps({"event": event, "by": by, "reason": detail, "at": at})
        with self.redis.pipeline() as pipe:
            try:
                if held is not None and self.seats.watch(pipe, held[0]).generation != held[1]:
                    return False
                pipe.multi()
                pipe.rpush(self.key("history", item_id), entry)
                pipe.execute()
                return True
            except Changed:
                return False

    def _move(
        self,
        item_id: str,
        by: str,
        actors: Callable[[Item], tuple[str, ...]],
        state: str,
        reason: str,
        only_from: tuple[str, ...] | None = None,
        handoff: _Handoff | None = None,
    ) -> Item | None:
        from scripts.swarm.store_faults import Changed

        for _ in range(MOVE_ATTEMPTS):
            try:
                return self._try_move(item_id, by, actors, state, reason, only_from, handoff)
            except Changed:
                continue
        raise Contended(f"message {item_id} changed meanwhile; run the command again")

    def _try_move(
        self,
        item_id: str,
        by: str,
        actors: Callable[[Item], tuple[str, ...]],
        state: str,
        reason: str,
        only_from: tuple[str, ...] | None,
        handoff: _Handoff | None,
    ) -> Item | None:
        key = self.key("item", item_id)
        with self.redis.pipeline() as pipe:
            pipe.watch(key)
            item = _item(pipe.hgetall(key), item_id)
            if not any(self.acts_for(by, address, pipe) for address in actors(item)):
                raise InboxError(f"message {item_id} belongs to {item.address}, not {by}")
            if only_from is not None and item.state not in only_from:
                return None
            if state == "confirmed" and item.state == "delivered" and item.delivery_session != self.session_id:
                return None
            if item.state in CLOSED:
                raise InboxError(f"message {item_id} is closed: {item.reason}")
            if handoff and (received := self._handoff_task(pipe, by, handoff.address)) is not None:
                from scripts.swarm_v2 import master_fence

                task, crossing = received
                transfer = replace(item, task=task, delivery_session="")
                moved = self._redirect_open(pipe, transfer, by, handoff.address, reason, handoff.receipt)
                master_fence.crossed(self, crossing, moved.id)
                return moved
            return self._finish_move(pipe, item, by, state, reason)

    def _finish_move(self, pipe: Any, item: Item, by: str, state: str, reason: str) -> Item | None:
        if item.fyi and state in ("read", "confirmed"):
            state, reason = "done", "done: information received"
        if state == "done" and not item.fyi and reason == "done":
            raise InboxError("done needs an outcome naming where the work went")
        if item.state == state:
            return item
        if state not in CLOSED and self.pool.holds(pipe, item):
            raise InboxError(f"message {item.id} waits in the master pool for the next master")
        if state == "delivered" and (self._owned(pipe, by) or self._reserved(pipe, item.id)):
            return None
        moved = replace(item, state=state, updated_at=now_ms(), reason=reason)
        if state == "delivered":
            moved = replace(moved, delivery_session=self.session_id)
        last = self.last_pending(pipe, item)
        pipe.multi()
        self.stage_move(pipe, item, moved, by, last)
        pipe.execute()
        return moved

    def _owned(self, pipe, by):
        key = owner_key(NameRegistry(pipe).resolve(by), self.world)
        pipe.watch(key)
        return pipe.get(key) is not None

    def _reserved(self, pipe, item_id):
        """True once a delivery owner may have submitted the item; one only reserved stays deliverable."""
        key = self.key("reservation", item_id)
        pipe.watch(key)
        held = pipe.get(key)
        if not held:
            return False
        pipe.watch(self.key("delivery", held))
        return pipe.hget(self.key("delivery", held), "state") != "reserved"

    def last_pending(self, pipe, item):
        pending = self.key("pending", item.address)
        pipe.watch(pending)
        return pipe.zscore(pending, item.id) is not None and pipe.zcard(pending) == 1

    def stage_move(self, pipe: Any, item: Item, moved: Item, by: str, last: bool, indexed: bool = True) -> None:
        """pipe is already in MULTI; indexed=False keeps a delivered item out of the redelivery index."""
        pipe.hset(self.key("item", item.id), mapping=_fields(moved))
        if moved.state in CLOSED:
            pipe.zrem(self.key("open", item.address), item.id)
            self.pool.stage_remove(pipe, item)
        if moved.state == "delivered" and indexed:
            pipe.zadd(self.key("delivered"), {item.id: moved.updated_at})
        else:
            pipe.zrem(self.key("delivered"), item.id)
        pipe.zrem(self.key("pending", item.address), item.id)
        if last:
            pipe.srem(self.key("waiting"), item.address)
        pipe.rpush(
            self.key("history", item.id),
            _entry(moved.state, by, moved.reason, moved.updated_at, moved.delivery_session),
        )
        if moved.state in CLOSED:
            self.stage_end(pipe, moved.id, moved.address)
            self.note_closed(pipe, moved.id, moved.address)


def _ending(item_id: str, address: str) -> str:
    return f"{item_id}\n{address}"


@contextmanager
def _read_calls(world: str, address: str, function: str) -> Iterator[None]:
    from scripts.inbox import store_calls
    from scripts.swarm.store_faults import Changed

    around = store_calls.CURRENT.get()
    if around is None:
        yield
        return
    requests = store_calls.Count(around)
    outcome = "ok"
    try:
        with store_calls.into(requests):
            yield
    except Changed:
        outcome = "changed"
        raise
    except Exception:
        outcome = "failed"
        raise
    finally:
        around.named(f"inbox:{function}:{world or 'controller'}:{address}:{outcome}", requests.seconds, requests.calls)


def _index_current(indexed, size, total: int) -> bool:
    return bool(indexed) and size is not None and int(size) == total


def _fields(item: Item) -> dict[str, str]:
    return {k: str(v) for k, v in asdict(item).items() if k != "scheduler_cron" or v}


def _order(item: Item) -> tuple[int, int, str]:
    return item.created_at, item.sequence, item.id


def _report_dropped(index, gone):
    for item_id in gone:
        print(f"agentihooks inbox: {index} lists message {item_id} whose record is gone; dropped it", file=sys.stderr)


def _present(item_ids, rows):
    items = [_parsed(raw) for raw in rows if raw]
    return items, [item_id for item_id, raw in zip(item_ids, rows) if not raw]


def _item(raw, item_id):
    if not raw:
        raise Gone(f"no message {item_id}")
    return _parsed(raw)


def _parsed(raw: dict[str, str]) -> Item:
    known = {field.name for field in fields(Item)}
    return Item(
        **{
            **{key: value for key, value in raw.items() if key in known},
            "created_at": int(raw["created_at"]),
            "updated_at": int(raw["updated_at"]),
            "sequence": int(raw.get("sequence", 0)),
            "fyi": raw.get("fyi") == "True",
            "scheduler_cron": raw.get("scheduler_cron") == "True",
        }
    )


def last_taker(entries: list[dict[str, Any]]) -> str:
    """Who last got or read the message of a history, '' for nobody; an entry that notes an event has no state."""
    return next((entry["by"] for entry in reversed(entries) if entry.get("state") in ("delivered", "read")), "")


def _entry(state: str, by: str, reason: str, at: int, session_id: str = "", *, handoff_id: str = "") -> str:
    entry = {"state": state, "by": by, "reason": reason, "at": at}
    if state == "delivered":
        entry["session_id"] = session_id
    if handoff_id:
        entry["handoff_id"] = handoff_id
    return json.dumps(entry)


def connect(environ: Any = None, client: Any = None) -> "InboxStore":
    """Open the inbox on the swarm Redis, through `client` when the caller holds its own client factory."""
    from scripts.inbox import outbox
    from scripts.inbox.seen import receiving_session
    from scripts.swarm.store import redis_client
    from scripts.swarm.store_faults import StoreError

    try:
        store = InboxStore((client or redis_client)(environ), session_id=receiving_session(environ))
    except StoreError as exc:
        raise Unreachable(f"Redis is unreachable ({exc}); the inbox refuses to run without it") from exc
    outbox.flush(store)
    return store
