"""Seat registry in Redis: swarm lane slots and the master as addresses `<seat>@<slug>` that outlive their occupants.

Each new occupant bumps the seat's generation; the occupancy history is append-only. Each seat also keeps
append-only recaps and learned notes that its occupants leave for the next; each learned note has a maturity.
Each swarm keeps one culture text that every occupant of every seat reads.
"""

import json
import os
import re
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from scripts.instruction_register.model import Outcome
from scripts.instruction_register.ports import Embedder
from scripts.swarm import naming
from scripts.swarm.keyspace import ROOT

PREFIX = f"{ROOT}:seat"
OCCUPY_ATTEMPTS = 5
LEARNED_WRITE_ATTEMPTS = 5
DEFAULT_LEARNED_CAP = 200
SCAN_PAGE = 1000
LEARNED_CLAIM_S = 60  # pragma: no mutate
EXITS_RELIST_S = 900  # pragma: no mutate
EXITS_PAGE = 2000
MEMORY_KINDS = ("history", "recaps", "learned")
MATURITIES = ("data", "note", "insight", "canon")
DEFAULT_MATURITY = "note"
CANON = "canon"
TTL = "ttl"
CULTURE_PREFIX = f"{ROOT}:culture"


class SeatError(RuntimeError):
    pass


@dataclass(frozen=True)
class Occupancy:
    occupant: str
    generation: int


@dataclass(frozen=True)
class ExitsPage:
    """Names of one page of the whole listing with their seats, and how many names the listing covered with it, 0 at
    its end."""

    seats: list[tuple[str, str]]
    after: int


def seat_address(slug: str, seat: str) -> str:
    return f"{seat}@{slug}"


def is_seat(address: str) -> bool:
    return "@" in address and naming.parse(address) is None


def of_swarm(address, slug, names=None):
    """A seat of the swarm, or the name the swarm gave one of its agents; names (the registry) resolves a name's code."""
    if is_seat(address):
        return address.endswith(f"@{slug}")
    if naming.legacy_slug(address) == slug:
        return True
    return names is not None and names.slug_of(address) == slug


def master_of(address, names=None):
    """The master seat of the swarm a seat or a swarm agent's name belongs to, '' for any other address."""
    if is_seat(address):
        return seat_address(address.split("@", 1)[1], "master")
    slug = names.slug_of(address) if names is not None else naming.legacy_slug(address)
    return seat_address(slug, "master") if slug else ""


class SeatRegistry:
    def __init__(self, redis: Any) -> None:
        self.redis = redis

    def key(self, address):
        return f"{PREFIX}:{address}"

    def occupy(self, address: str, occupant: str, at: int) -> int:
        from scripts.storage.errors import Changed

        key = self.key(address)
        for _ in range(OCCUPY_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    generation = self.watch(pipe, address).generation + 1
                    pipe.multi()
                    pipe.hset(key, mapping={"occupant": occupant, "generation": generation})
                    entry = {"generation": generation, "occupant": occupant, "at": at}
                    pipe.rpush(f"{key}:history", json.dumps(entry))
                    pipe.set(f"{PREFIX}-of:{occupant}", address)
                    slug = address.rpartition("@")[2]
                    pipe.sadd(self.seat_index(slug), address)
                    pipe.sadd(self.unsettled_key(slug), occupant)
                    if legacy := naming.legacy_slug(occupant):
                        pipe.sadd(f"{PREFIX}-legacy:{legacy}", occupant)
                    pipe.execute()
                    return generation
                except Changed:
                    continue
        raise SeatError(f"seat {address} kept changing; {occupant} could not take it")

    def watch(self, pipe, address):
        pipe.watch(self.key(address))
        return _occupancy(pipe.hgetall(self.key(address)))

    def watch_receiver(self, pipe: Any, address: str) -> str:
        held = self.watch(pipe, address)
        if not held.occupant:
            return ""
        identity = f"{PREFIX}-of:{held.occupant}"
        pipe.watch(identity, f"{identity}:exit")
        if pipe.get(identity) != address or self.left(held.occupant, address):
            return ""
        return held.occupant

    def occupant(self, address: str) -> Occupancy:
        return _occupancy(self.redis.hgetall(self.key(address)))

    def occupants(self, addresses: Iterable[str]) -> dict[str, Occupancy]:
        seats = list(dict.fromkeys(addresses))
        if not seats:
            return {}
        with self.redis.pipeline(transaction=False) as pipe:
            for address in seats:
                pipe.hgetall(self.key(address))
            rows = pipe.execute()
        return {address: _occupancy(row) for address, row in zip(seats, rows)}

    def seat_of(self, name: str, reader: Any = None) -> str:
        reader = reader if reader is not None else self.redis
        name = naming.NameRegistry(self.redis).resolve(name, reader)
        address = reader.get(f"{PREFIX}-of:{name}") or ""
        occupant = _occupancy(reader.hgetall(self.key(address))) if address else None
        return address if occupant and occupant.occupant == name else ""

    def recipient(self, address: str) -> str:
        address = naming.NameRegistry(self.redis).resolve(address)
        if naming.lane_of(address) == "master":
            return self.seat_of(address) or address
        return address

    def known_seat(self, name: str) -> str:
        return self.redis.get(f"{PREFIX}-of:{name}") or ""

    def agent_names(self, slug: str) -> list[str]:
        """Every agent the swarm seated: its registered names, and names from before the registry."""
        return [name for name, _ in self.agent_seats(slug)]

    def agent_seats(self, slug: str) -> list[tuple[str, str]]:
        old = self._legacy_names(slug)
        named = [row["name"] for row in naming.NameRegistry(self.redis).names(slug)]
        seats = self._known_seats(old + named)
        legacy = [(name, seat) for name, seat in zip(old, seats[: len(old)]) if seat]
        seated = [(name, seat) for name, seat in zip(named, seats[len(old) :]) if seat]
        return legacy + seated

    def _legacy_names(self, slug: str) -> list[str]:
        """The swarm's names from before the registry: scanned from the keyspace once, then kept in a set that
        seating a name of that style adds to."""
        key = f"{PREFIX}-legacy:{slug}"
        if not self.redis.exists(self.legacy_listed(slug)):
            prefix = f"{PREFIX}-of:"
            found = self.redis.scan_iter(match=f"{prefix}{slug}-*", count=SCAN_PAGE)
            old = [name for pointer in found if naming.legacy_slug(name := pointer[len(prefix) :]) == slug]
            with self.redis.pipeline() as pipe:
                if old:
                    pipe.sadd(key, *old)
                pipe.set(self.legacy_listed(slug), 1)
                pipe.execute()
        return sorted(self.redis.smembers(key))

    def legacy_listed(self, slug: str) -> str:
        """The key marking that the swarm's old style names were scanned into their set; without it the next listing
        scans again."""
        return f"{PREFIX}-legacy:{slug}:listed"

    def unsettled_key(self, slug: str) -> str:
        """The set of names the exits sweep still has to look at: seated and not yet found settled in every world, or
        reached by mail since."""
        return f"{self.seat_index(slug)}:unsettled"

    def exits_listed(self, slug: str) -> str:
        """The key marking that a full listing filled the unsettled names; without it each sweep lists a page of the
        seated names. It ends after EXITS_RELIST_S, so an agent that a process of an older release seated, or sent
        mail to after its exit was settled, is found by the next listing."""
        return f"{self.seat_index(slug)}:exits-listed"

    def _swept_key(self, slug: str) -> str:
        return f"{self.seat_index(slug)}:swept"

    def exits_cursor(self, slug: str) -> str:
        """The key that holds how many names of the whole listing its pages covered so far."""
        return f"{self.seat_index(slug)}:exits-cursor"

    def exits_page(self, slug: str) -> ExitsPage | None:
        """The next EXITS_PAGE names of the whole listing that point to a seat, the old style names and then every
        minted name, or None while the marker stands. Only their seat pointers are read."""
        if self.redis.exists(self.exits_listed(slug)):
            return None
        start = int(self.redis.get(self.exits_cursor(slug)) or 0)
        ends = start + EXITS_PAGE
        old = self._legacy_names(slug)
        registry = naming.NameRegistry(self.redis)
        minted = registry.minted(slug)
        named = minted[max(start - len(old), 0) : max(ends - len(old), 0)]
        resolved = registry.resolve_many(named)
        names = [*old[start:ends], *(resolved[name] for name in named)]
        seats = [(name, seat) for name, seat in zip(names, self._known_seats(names)) if seat]
        return ExitsPage(seats, ends if ends < len(old) + len(minted) else 0)

    def unsettled_seats(self, slug: str) -> list[tuple[str, str]]:
        names: list[str] = sorted(self.redis.smembers(self.unsettled_key(slug)))
        return [(name, seat) for name, seat in zip(names, self._known_seats(names)) if seat]

    def reopen_exits(self, slug: str, names: Collection[str]) -> None:
        if names:
            self.redis.sadd(self.unsettled_key(slug), *names)

    def close_exits(self, slug: str, names: Collection[str]) -> None:
        if names:
            self.redis.srem(self.unsettled_key(slug), *names)

    def list_exits(self, slug: str, unsettled: Collection[str], after: int) -> None:
        """Keep the names a page of the whole listing found unsettled and where the listing goes on; after its last
        page the marker stands."""
        self.reopen_exits(slug, unsettled)
        if after:
            self.redis.set(self.exits_cursor(slug), after, ex=EXITS_RELIST_S)
            return
        with self.redis.pipeline() as pipe:
            pipe.delete(self.exits_cursor(slug))
            pipe.set(self.exits_listed(slug), 1, ex=EXITS_RELIST_S)
            pipe.execute()

    def swept_seats(self, slug: str, seats: set[str]) -> set[str]:
        """Every seat a sweep found an agent on, with seats, which it adds."""
        held: set[str] = self.redis.smembers(self._swept_key(slug))
        if seats - held:
            self.redis.sadd(self._swept_key(slug), *(seats - held))
        return held | seats

    def sweep_keys(self, slug: str) -> list[str]:
        return [self.unsettled_key(slug), self.exits_listed(slug), self.exits_cursor(slug), self._swept_key(slug)]

    def _known_seats(self, names):
        return [seat or "" for seat in self.redis.mget([f"{PREFIX}-of:{name}" for name in names])] if names else []

    def exits(self, names: list[str]) -> dict[str, dict[str, str]]:
        raw = self.redis.mget([f"{PREFIX}-of:{name}:exit" for name in names]) if names else []
        return {name: json.loads(value or "{}") for name, value in zip(names, raw)}

    def record_exit(self, name: str, seat: str, reason: str) -> None:
        """The first exit of each occupancy stands; a life seated again records its next exit."""
        held = self.known_seat(name)
        generation = self.occupant(held).generation if held else 0
        record = {"seat": seat, "reason": reason, "generation": generation}
        earlier = self.exit_of(name)
        replace = bool(earlier) and earlier.get("generation") != generation
        self.redis.set(f"{PREFIX}-of:{name}:exit", json.dumps(record), nx=not replace)

    def exit_of(self, name: str) -> dict[str, str]:
        return json.loads(self.redis.get(f"{PREFIX}-of:{name}:exit") or "{}")

    def left(self, name: str, seat: str) -> bool:
        """name exited while holding seat's current occupancy, so it takes no more of its mail."""
        with self.redis.pipeline(transaction=False) as pipe:
            pipe.get(f"{PREFIX}-of:{name}:exit")
            pipe.hgetall(self.key(seat))
            left, held = pipe.execute()
        return json.loads(left or "{}").get("generation") == _occupancy(held).generation

    def kept_by(self, names: list[str]) -> dict[str, str]:
        """The seat each of ``names``, all of them current names, holds and has not left, '' for one with none."""
        known = dict(zip(names, self._known_seats(names), strict=True))
        held, exits = self.occupants(seat for seat in known.values() if seat), self.exits(names)
        return {
            name: seat
            if seat and held[seat].occupant == name and exits[name].get("generation") != held[seat].generation
            else ""
            for name, seat in known.items()
        }

    def keys_of(self, name: str, seat: str) -> list[str]:
        """The keys that say which seat name holds and whether it left it; seat is the one it holds now, '' for none."""
        return [f"{PREFIX}-of:{name}", f"{PREFIX}-of:{name}:exit", *([self.key(seat)] if seat else [])]

    def history(self, address):
        return [json.loads(entry) for entry in self.redis.lrange(f"{self.key(address)}:history", 0, -1)]

    def histories(self, addresses: list[str]) -> dict[str, list[dict[str, Any]]]:
        """``history`` of each of ``addresses``, read together."""
        if not addresses:
            return {}
        with self.redis.pipeline(transaction=False) as pipe:
            for address in addresses:
                pipe.lrange(f"{self.key(address)}:history", 0, -1)
            rows = pipe.execute()
        return {address: [json.loads(entry) for entry in row] for address, row in zip(addresses, rows, strict=True)}

    def note(self, address, event, detail, at):
        """An event on the seat's history that leaves its occupant and generation unchanged."""
        seat = self.occupant(address)
        entry = {"generation": seat.generation, "occupant": seat.occupant, "at": at, "event": event, "detail": detail}
        self.redis.rpush(f"{self.key(address)}:history", json.dumps(entry))

    def swarm_keys(self, slug: str) -> list[str]:
        """The swarm's seats with their history and memory, and the seat pointers of its agents."""
        seat = re.compile(rf"{re.escape(PREFIX)}:[^:@]+@{re.escape(slug)}(:({'|'.join(MEMORY_KINDS)}))?")
        found = self.redis.scan_iter(match=f"{PREFIX}:*@{slug}*", count=SCAN_PAGE)
        keys = [key for key in found if seat.fullmatch(key)]
        agents = sorted(f"{PREFIX}-of:{name}" for name in self.agent_names(slug))
        return sorted(keys) + agents + [f"{key}:exit" for key in agents if self.redis.exists(f"{key}:exit")]

    def seat_index(self, slug: str) -> str:
        """The set of every seat address of the swarm that an occupant ever took, written as it is taken."""
        return f"{PREFIX}-index:{slug}"

    def swarm_seats(self, slug: str) -> list[str]:
        return sorted(self.redis.smembers(self.seat_index(slug)))


def _learned_cap() -> int:
    try:
        cap = int(os.environ.get("AGENTIHOOKS_SEAT_LEARNED_CAP", str(DEFAULT_LEARNED_CAP)))
    except ValueError:
        raise SeatError("AGENTIHOOKS_SEAT_LEARNED_CAP must be a non negative integer") from None
    if cap < 0:
        raise SeatError("AGENTIHOOKS_SEAT_LEARNED_CAP must be a non negative integer")
    return cap


def _due(notes: list[dict[str, Any]], at: int, cap: int) -> bool:
    """Whether the live notes other than canon exceed the cap or any live note's time to live ran out at `at`."""
    live = [note for note in notes if "retired" not in note]
    return sum(note["maturity"] != CANON for note in live) > cap or any(_ended(note, at) for note in live)


def _ended(note: dict[str, Any], at: int) -> bool:
    """Whether the note's time to live ran out at `at`; canon follows the rule of standing entries."""
    from scripts import ttl

    return ttl.standing_ended(note, at) if note["maturity"] == CANON else ttl.expired(note, at)


def _lapsed(at: int) -> dict[str, Any]:
    """The retired record of a note whose time to live ran out."""
    return {"by": TTL, "reason": "time to live ended", "at": at}


def _read_at(notes: list[dict[str, Any]], at: int) -> list[dict[str, Any]]:
    """The notes as a reader sees them at `at`: a live canon note past its end reads as retired by its time to live."""
    return [
        {**note, "retired": _lapsed(at)}
        if note["maturity"] == CANON and "retired" not in note and _ended(note, at)
        else note
        for note in notes
    ]


class SeatMemory:
    def __init__(self, redis: Any) -> None:
        self.redis = redis

    def key(self, address: str, kind: str) -> str:
        return f"{PREFIX}:{address}:{kind}"

    def add_recap(self, address, occupant, task, text, at):
        entry = {"occupant": occupant, "task": task, "text": text, "at": at}
        self.redis.rpush(self.key(address, "recaps"), json.dumps(entry))

    def recaps(self, address):
        return [json.loads(entry) for entry in reversed(self.redis.lrange(self.key(address, "recaps"), 0, -1))]

    def learn(
        self,
        address: str,
        occupant: str,
        text: str,
        at: int,
        maturity: str = DEFAULT_MATURITY,
        failed: list[Outcome] | None = None,
        warrant: str = "",
    ) -> tuple[int, tuple[int, ...]]:
        from scripts.instruction_register.swarm import register_note

        _known(maturity)
        entry: dict[str, Any] = {"occupant": occupant, "text": text, "at": at, "maturity": maturity}
        if maturity != CANON:
            from scripts import ttl

            entry["ends_at"] = ttl.ends_at(at)
        if warrant:
            entry["warrant"] = warrant
        number = self._write_learned(address, at, _learned_cap(), entry)
        return number, register_note(self, address, number, failed)

    def prune(self, slug: str, at: int, *, ended: bool = False) -> dict[str, int]:
        """Retire each seat's notes past the cap and, when `ended`, the notes whose time to live ran out at `at`."""
        cap = _learned_cap()
        redis = self.redis
        claim = f"{self.learned_index(slug)}:prune"
        token = uuid4().hex

        def release(pipe: Any) -> None:
            if pipe.get(claim) == token:
                pipe.multi()
                pipe.delete(claim)

        if redis.set(claim, token, nx=True, ex=LEARNED_CLAIM_S):
            try:
                learned = re.compile(rf"{re.escape(PREFIX)}:([^:@]+@{re.escape(slug)}):learned")
                keys = redis.scan_iter(match=f"{PREFIX}:*@{slug}:learned", count=SCAN_PAGE)
                addresses = {match.group(1) for key in keys if (match := learned.fullmatch(key))}
                return {address: self._write_learned(address, at, cap, ended=ended) for address in sorted(addresses)}
            finally:
                redis.transaction(release, claim)
        raise SeatError("learned note pruning is already running for this swarm")

    def expire(self, slug: str, at: int) -> dict[str, int]:
        """Retire the notes past the cap or past their time to live at `at` on each seat in the swarm's learned
        index, reading every list in one round trip and writing only the seats holding a note to retire; the tick
        calls it, so it scans no keyspace."""
        cap = _learned_cap()
        addresses = sorted(self.redis.smembers(self.learned_index(slug)))
        due = [address for address, notes in self._learned_lists(addresses) if _due(notes, at, cap)]
        return {address: self._write_learned(address, at, cap, ended=True) for address in due}

    def _write_learned(
        self, address: str, at: int, cap: int, entry: dict[str, Any] | None = None, ended: bool = False
    ) -> int:
        """Append `entry` when given and retire the oldest live notes past the cap and, when `ended`, every live note
        whose time to live has run out at `at`; canon never counts against the cap."""
        from scripts.instruction_register.swarm import unindex_notes
        from scripts.storage.errors import Changed

        key = self.key(address, "learned")
        for _ in range(LEARNED_WRITE_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    pipe.watch(key)
                    notes = [_entry(raw) for raw in pipe.lrange(key, 0, -1)]
                    if entry is not None:
                        notes.append(entry)
                    live = [(number, note) for number, note in enumerate(notes) if "retired" not in note]
                    active = [(number, note) for number, note in live if note["maturity"] != CANON]
                    capped = {"by": "cap", "reason": f"AGENTIHOOKS_SEAT_LEARNED_CAP={cap}", "at": at}
                    retiring = [(number, note, capped) for number, note in active[: max(0, len(active) - cap)]]
                    over = {number for number, _, _ in retiring}
                    if ended:
                        retiring += [(n, note, _lapsed(at)) for n, note in live if n not in over and _ended(note, at)]
                    pipe.multi()
                    if entry is not None:
                        pipe.rpush(key, json.dumps(entry))
                        pipe.sadd(self.learned_index(address.rpartition("@")[2]), address)
                    for number, note, retired in retiring:
                        pipe.lset(key, number, json.dumps({**note, "retired": retired}))
                    unindex_notes(pipe, address, (index + 1 for index, _, _ in retiring))
                    pipe.execute()
                    return len(notes) if entry is not None else len(retiring)
                except Changed:
                    continue
        raise SeatError(f"seat {address} kept changing; learned notes could not be written")

    def learned_index(self, slug: str) -> str:
        """The set of the swarm's seat addresses that hold a learned list."""
        return f"{PREFIX}-learned:{slug}"

    def learned_seats(self, slug: str, keys: Iterable[str]) -> set[str]:
        """The swarm's seat addresses whose learned list is among the keys."""
        start, end = f"{PREFIX}:", ":learned"
        return {key[len(start) : -len(end)] for key in keys if key.startswith(start) and key.endswith(f"@{slug}{end}")}

    def learned(self, address: str) -> list[dict[str, Any]]:
        """The seat's notes in number order; a canon note past its end reads as retired by its time to live even
        before the tick retires it."""
        return _read_at([_entry(raw) for raw in self.redis.lrange(self.key(address, "learned"), 0, -1)], _now_ms())

    def _learned_lists(self, addresses: list[str]) -> list[tuple[str, list[dict[str, Any]]]]:
        """Each address with its notes, all read in one round trip."""
        with self.redis.pipeline(transaction=False) as pipe:
            for address in addresses:
                pipe.lrange(self.key(address, "learned"), 0, -1)
            lists: list[list[str]] = pipe.execute()
        return [(address, [_entry(raw) for raw in raws]) for address, raws in zip(addresses, lists)]

    def reindex(self, slug: str, embedder: Embedder | None = None) -> dict[str, tuple[Outcome, ...]]:
        """Embed the notes of every seat in the swarm's learned index again; one caller at a time first scans for
        learned lists without an index entry and adds their seats."""
        from scripts.instruction_register.swarm import reindex_notes

        index = self.learned_index(slug)
        claim = f"{index}:claim"
        if self.redis.set(claim, 1, nx=True, ex=LEARNED_CLAIM_S):
            try:
                pattern = f"{PREFIX}:*@{slug}:learned"
                found: list[str] = list(self.redis.scan_iter(match=pattern, count=SCAN_PAGE))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
                if seats := self.learned_seats(slug, found):
                    self.redis.sadd(index, *seats)
            finally:
                self.redis.delete(claim)
        return {address: reindex_notes(self, address, embedder) for address in sorted(self.redis.smembers(index))}

    def scoped(
        self, slug: str, address: str, *, all_seats: bool = False, retired: bool = False
    ) -> list[dict[str, Any]]:
        """The seat's own notes with the shared canon and insights, or every seat's: the live notes, or the retired
        ones instead."""
        selected: list[dict[str, Any]] = []
        learned = re.compile(rf"{re.escape(PREFIX)}:([^:@]+@{re.escape(slug)}):learned")
        keys = [self.key(seat, "learned") for seat in self.redis.smembers(self.learned_index(slug))]
        seats = {match.group(1) for key in keys if (match := learned.fullmatch(key))}
        at = _now_ms()
        for seat, notes in self._learned_lists(sorted(seats)):
            for number, note in enumerate(_read_at(notes, at), 1):
                shared = all_seats or seat == address or note["maturity"] in (CANON, "insight")
                if ("retired" in note) == retired and shared:
                    selected.append({**note, "seat": seat, "number": number})
        return selected

    def promote(
        self, address: str, number: int, maturity: str, by: str, reason: str, at: int, warrant: str = ""
    ) -> dict[str, Any]:
        """Raise learned note `number` (1 based) on the seat to a higher maturity, keeping who and why and the
        warrant given; a canon note that carries no warrant takes one without rising."""
        _known(maturity)
        key = self.key(address, "learned")
        raw = self.redis.lindex(key, number - 1) if number > 0 else None
        if raw is None:
            raise SeatError(f"seat {address} has no learned note {number}")
        entry = _entry(raw)
        held = entry["maturity"]
        bare = "retired" not in entry and not entry.get("warrant")
        records = maturity == held == CANON and bool(warrant) and bare
        if MATURITIES.index(maturity) <= MATURITIES.index(held) and not records:
            raise SeatError(f"learned note {number} is already {held}; promote only raises it")
        if not reason.strip():
            raise SeatError("a promotion needs a reason")
        step = {"from": held, "to": maturity, "by": by, "reason": reason, "at": at}
        entry = _judged({**entry, "maturity": maturity, "promotions": [*entry.get("promotions", []), step]}, at)
        if warrant:
            entry["warrant"] = warrant
        self.redis.lset(key, number - 1, json.dumps(entry))
        return entry

    def retire(
        self, address: str, number: int, by: str, reason: str, at: int, successor: int | None = None
    ) -> dict[str, Any]:
        """Retire learned note `number` (1 based) so no later occupant reads it; its number stays taken. A successor
        is the live note of the same seat that replaces it."""

        def retired(entry: dict[str, Any], notes: list[dict[str, Any]]) -> dict[str, Any]:
            if "retired" in entry:
                raise SeatError(f"learned note {number} is already retired")
            if not reason.strip():
                raise SeatError("a retirement needs a reason")
            record: dict[str, Any] = {"by": by, "reason": reason, "at": at}
            if successor is not None:
                if successor == number:
                    raise SeatError(f"learned note {number} cannot be its own successor")
                if not 0 < successor <= len(notes):
                    raise SeatError(f"seat {address} has no learned note {successor} to succeed note {number}")
                if "retired" in notes[successor - 1]:
                    raise SeatError(f"learned note {successor} is retired and cannot succeed note {number}")
                record["successor"] = successor
            return {**entry, "retired": record}

        return self._rewrite(address, number, retired)

    def restore(
        self, address: str, number: int, by: str, reason: str, at: int, retired: dict[str, Any]
    ) -> dict[str, Any]:
        """Bring retired learned note `number` (1 based) back to the seat while its retired record is still the one
        given, keeping who restored it, why, the record it undid and an end the operator forced that is still ahead."""
        from scripts import ttl

        def restored(entry: dict[str, Any], _: list[dict[str, Any]]) -> dict[str, Any]:
            if "retired" not in entry:
                raise SeatError(f"learned note {number} is not retired")
            if entry["retired"] != retired:
                raise SeatError(f"learned note {number} was retired again since it was read")
            if not reason.strip():
                raise SeatError("a restoration needs a reason")
            step = {"by": by, "reason": reason, "at": at, "retired": retired}
            kept = {name: value for name, value in entry.items() if name != "retired"}
            kept["restorations"] = [*entry.get("restorations", []), step]
            holds = kept["maturity"] == CANON and ttl.forced(kept) and not ttl.standing_ended(kept, at)
            return kept if holds else _judged(kept, at)

        return self._rewrite(address, number, restored)

    def renew(
        self,
        address: str,
        number: int,
        by: str,
        reason: str,
        at: int,
        ttl_ms: int | None = None,
        forced: str = "",
    ) -> dict[str, Any]:
        """Give canon note `number` (1 based) a new end, seven days after `at` by default, later only with the
        operator's words in `forced`; a canon note its time to live retired comes back."""
        from scripts import ttl
        from scripts.instruction_register.swarm import register_note

        kept_words = ttl.forced({ttl.FORCED: forced})
        try:
            end = ttl.ends_at(at, ttl_ms, operator=kept_words)
        except ttl.TtlError as error:
            raise SeatError(str(error)) from error

        def renewed(entry: dict[str, Any], _: list[dict[str, Any]]) -> dict[str, Any]:
            if entry["maturity"] != CANON:
                raise SeatError(f"learned note {number} is {entry['maturity']}; renew is for canon")
            if entry.get("retired", {}).get("by", TTL) != TTL:
                raise SeatError(f"learned note {number} is retired; only a note its time to live ended is renewed")
            if not reason.strip():
                raise SeatError("a renewal needs a reason")
            step = {"by": by, "reason": reason, "at": at}
            kept = {name: value for name, value in _judged(entry, at).items() if name != "retired"}
            dated = {} if ttl_ms is None else {"ends_at": end}
            words = {ttl.FORCED: forced} if kept_words else {}
            return {**kept, **dated, **words, "renewals": [*entry.get("renewals", []), step]}

        entry = self._rewrite(address, number, renewed)
        register_note(self, address, number)
        return entry

    def rerecord(self, address: str, number: int, retired: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        """Replace the retired record of learned note `number` (1 based) while it is still the one given; the note
        stays retired."""

        def recorded(entry: dict[str, Any], _: list[dict[str, Any]]) -> dict[str, Any]:
            if entry.get("retired") != retired:
                raise SeatError(f"learned note {number} changed since it was read")
            return {**entry, "retired": record}

        return self._rewrite(address, number, recorded)

    def room(self, address: str) -> int:
        """How many more live notes below canon the seat takes before the learned cap retires its oldest."""
        active = sum("retired" not in note and note["maturity"] != CANON for note in self.learned(address))
        return max(0, _learned_cap() - active)

    def demote(self, address: str, number: int, maturity: str, by: str, reason: str, at: int) -> dict[str, Any]:
        """Lower learned note `number` (1 based) on the seat to a lower maturity, keeping who lowered it, why and the
        warrant it lost."""
        _known(maturity)

        def lowered(entry: dict[str, Any], _: list[dict[str, Any]]) -> dict[str, Any]:
            held = entry["maturity"]
            if "retired" in entry:
                raise SeatError(f"learned note {number} is retired; a retired note is not demoted")
            if MATURITIES.index(maturity) >= MATURITIES.index(held):
                raise SeatError(f"learned note {number} is {held}; demote only lowers it")
            if not reason.strip():
                raise SeatError("a demotion needs a reason")
            step = {"from": held, "to": maturity, "by": by, "reason": reason, "at": at}
            if "warrant" in entry:
                step["warrant"] = entry["warrant"]
            kept = {name: value for name, value in entry.items() if name != "warrant"}
            return _judged({**kept, "maturity": maturity, "demotions": [*entry.get("demotions", []), step]}, at)

        return self._rewrite(address, number, lowered)

    def _rewrite(
        self, address: str, number: int, change: Callable[[dict[str, Any], list[dict[str, Any]]], dict[str, Any]]
    ) -> dict[str, Any]:
        """Replace learned note `number` (1 based) with what `change` makes of it and of the seat's notes, again
        when another writer changed the seat's list in between."""
        from scripts.instruction_register.swarm import unindex_notes
        from scripts.storage.errors import Changed

        key = self.key(address, "learned")
        for _ in range(LEARNED_WRITE_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    pipe.watch(key)
                    notes = [_entry(raw) for raw in pipe.lrange(key, 0, -1)]
                    if not 0 < number <= len(notes):
                        raise SeatError(f"seat {address} has no learned note {number}")
                    entry = change(notes[number - 1], notes)
                    pipe.multi()
                    pipe.lset(key, number - 1, json.dumps(entry))
                    if "retired" in entry and "retired" not in notes[number - 1]:
                        unindex_notes(pipe, address, (number,))
                    pipe.execute()
                    return entry
                except Changed:
                    continue
        raise SeatError(f"seat {address} kept changing; learned note {number} could not be written")


class SwarmCulture:
    """One shared text per swarm, kept apart from the swarm's own keys so it outlives a swarm remove. A culture
    built with a check hands it the swarm and the caller of every write before anything is written; the swarm
    store builds its culture with one, and a culture built with none has no swarm to ask. Each instruction line ends
    seven days after it is written (scripts.ttl); its write and end times live in the dates hash beside the text, so
    the text reads the same, and a line without one ends seven days after the ship date."""

    def __init__(self, redis: Any, admit: Callable[[str, str], None] | None = None) -> None:
        self.redis = redis
        self.admit = admit

    def key(self, slug: str) -> str:
        return f"{CULTURE_PREFIX}:{slug}"

    def set(
        self, slug: str, text: str, *, by: str = "", ttl_ms: int | None = None, operator: bool = False
    ) -> tuple[Outcome, ...]:
        """Replace the culture text; each added or changed line ends seven days after now, and with `ttl_ms` given
        every line ends that long after now, above seven days only when `operator` holds."""
        from scripts.instruction_register.swarm import reindex_culture

        if self.admit:
            self.admit(slug, by)
        _ttl_allowed(ttl_ms, operator)
        previous = self.get(slug).splitlines()
        self.redis.set(self.key(slug), text)
        fresh = text.splitlines() if ttl_ms is not None else set(text.splitlines()) - set(previous)
        self._stamp(slug, text, fresh, ttl_ms, operator)
        return reindex_culture(self, slug)

    def dates_key(self, slug: str) -> str:
        """The hash of each instruction line's write and end times, keyed by the line."""
        return f"{self.key(slug)}:dates"

    def _stamp(
        self, slug: str, text: str, fresh: Collection[str], ttl_ms: int | None = None, operator: bool = False
    ) -> None:
        """Date the `fresh` instruction lines of `text`, written or changed now, and drop the dates of lines `text`
        lacks; an untouched line keeps its date, and one never dated keeps the ship date fallback."""
        from scripts import ttl
        from scripts.instruction_register.swarm_sources import culture_entries

        at = _now_ms()
        lines = {entry.text for entry in culture_entries(text)}
        key = self.dates_key(slug)
        if stale := set(self.redis.hkeys(key)) - lines:
            self.redis.hdel(key, *stale)
        if stamped := lines & set(fresh):
            dated = json.dumps({"at": at, "ends_at": ttl.ends_at(at, ttl_ms, operator=operator)})
            self.redis.hset(key, mapping=dict.fromkeys(stamped, dated))

    def remove(self, slug: str, number: int, *, by: str = "") -> str:
        """Remove instruction line `number` (1 based, as culture show prints the text) and unindex it."""
        from scripts.instruction_register.swarm_sources import culture_entries

        if self.admit:
            self.admit(slug, by)

        def chosen(lines: list[str], _: dict[str, str]) -> set[int]:
            if not 0 < number <= len(lines) or not culture_entries(lines[number - 1]):
                raise SeatError(f"swarm {slug} culture has no instruction line {number}")
            return {number - 1}

        self._drop(slug, chosen)
        return self.get(slug)

    def expire(self, slug: str, now_ms: int) -> list[str]:
        """Remove and unindex every instruction line whose end has come; the tick calls it, so it admits no caller."""
        from scripts import ttl
        from scripts.instruction_register.swarm_sources import culture_entries

        def ended(lines: list[str], dates: dict[str, str]) -> set[int]:
            return {
                index
                for index, line in enumerate(lines)
                if culture_entries(line) and ttl.expired(_dated(dates.get(line.splitlines()[0])), now_ms)
            }

        return self._drop(slug, ended)

    def _drop(self, slug: str, choose: Callable[[list[str], dict[str, str]], Collection[int]]) -> list[str]:
        """Remove the lines `choose` picks from the text and the dates hash at once, then unindex the removed lines."""
        from scripts.instruction_register.swarm import unindex_culture
        from scripts.storage.errors import Changed

        key, dates_key = self.key(slug), self.dates_key(slug)
        for _ in range(LEARNED_WRITE_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    pipe.watch(key, dates_key)
                    lines: list[str] = (pipe.get(key) or "").splitlines(keepends=True)
                    picked = choose(lines, pipe.hgetall(dates_key))
                    kept = [line for index, line in enumerate(lines) if index not in picked]
                    remaining = {line.splitlines()[0] for line in kept}
                    gone = [lines[index].splitlines()[0] for index in sorted(picked)]
                    gone = [line for line in dict.fromkeys(gone) if line not in remaining]
                    if not picked:
                        return []
                    pipe.multi()
                    pipe.set(key, "".join(kept))
                    if gone:
                        pipe.hdel(dates_key, *gone)
                    pipe.execute()
                    break
                except Changed:
                    continue
        else:
            raise SeatError(f"swarm {slug} culture kept changing; lines could not be removed")
        unindex_culture(self, slug, gone)
        return gone

    def get(self, slug: str) -> str:
        return self.redis.get(self.key(slug)) or ""

    def add(
        self,
        slug: str,
        text: str,
        failed: list[Outcome] | None = None,
        *,
        by: str = "",
        ttl_ms: int | None = None,
        operator: bool = False,
    ) -> str:
        """Append one instruction line ending `ttl_ms` after now, seven days by default; above seven days only when
        `operator` holds."""
        from scripts.instruction_register.swarm import register_culture
        from scripts.storage.errors import Changed

        if self.admit:
            self.admit(slug, by)
        _ttl_allowed(ttl_ms, operator)
        if not text.strip() or text.splitlines() != [text] or text.lstrip().startswith("#"):
            raise SeatError("culture add needs one instruction line")
        line = text if text.lstrip().startswith("- ") else f"- {text}"
        key = self.key(slug)
        for _ in range(LEARNED_WRITE_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    pipe.watch(key)
                    previous: str = pipe.get(key) or ""
                    kept = "".join(item for item in previous.splitlines(keepends=True) if item.splitlines()[0] != line)
                    separator = "\n" if kept and not kept.endswith(("\n", "\r")) else ""
                    current = f"{kept}{separator}{line}\n"
                    pipe.multi()
                    pipe.set(key, current)
                    pipe.execute()
                    break
                except Changed:
                    continue
        else:
            raise SeatError(f"swarm {slug} culture kept changing; instruction could not be added")
        self._stamp(slug, current, {line}, ttl_ms, operator)
        register_culture(self, slug, line, failed)
        return self.get(slug)


def _now_ms() -> int:
    """The wall clock in epoch milliseconds."""
    return int(time.time() * 1000)


def _ttl_allowed(ttl_ms: int | None, operator: bool) -> None:
    """Refuse a culture time to live that is not positive, or above seven days from anyone but the operator."""
    from scripts import ttl

    try:
        ttl.ends_at(0, ttl_ms, operator=operator)
    except ttl.TtlError as error:
        raise SeatError(str(error)) from error


def _judged(entry: dict[str, Any], at: int) -> dict[str, Any]:
    """The note judged afresh at `at`: below canon it carries its end seven days later, canon its renewal day, which
    its end is counted from."""
    from scripts import ttl

    kept = {name: value for name, value in entry.items() if name not in ("ends_at", "renewed_at", ttl.FORCED)}
    return {**kept, "renewed_at": at} if kept["maturity"] == CANON else {**kept, "ends_at": ttl.ends_at(at)}


def _dated(raw: str | None) -> dict[str, Any]:
    """A culture line's stored write and end times, empty for a line written before lines carried them."""
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _known(maturity):
    if maturity not in MATURITIES:
        raise SeatError(f"maturity is one of {', '.join(MATURITIES)}, not {maturity}")


def _entry(raw):
    return {"maturity": DEFAULT_MATURITY, **json.loads(raw)}


def _occupancy(raw):
    return Occupancy(raw.get("occupant", ""), int(raw.get("generation", 0)))
