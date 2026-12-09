"""Seat registry in Redis: swarm lane slots and the master as addresses `<seat>@<slug>` that outlive their occupants.

Each new occupant bumps the seat's generation; the occupancy history is append-only. Each seat also keeps
append-only recaps and learned notes that its occupants leave for the next; each learned note has a maturity.
Each swarm keeps one culture text that every occupant of every seat reads.
"""

import json
import os
import re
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
LEARNED_RESCAN_S = 3600  # pragma: no mutate
LEARNED_CLAIM_S = 60  # pragma: no mutate
MEMORY_KINDS = ("history", "recaps", "learned", "checkpoints")
MATURITIES = ("data", "note", "insight", "canon")
DEFAULT_MATURITY = "note"
CANON = "canon"
CULTURE_PREFIX = f"{ROOT}:culture"


class SeatError(RuntimeError):
    pass


@dataclass(frozen=True)
class Occupancy:
    occupant: str
    generation: int


def seat_address(slug, seat):
    return f"{seat}@{slug}"


def is_seat(address):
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
        from redis.exceptions import WatchError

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
                    pipe.sadd(self.seat_index(address.rpartition("@")[2]), address)
                    if legacy := naming.legacy_slug(occupant):
                        pipe.sadd(f"{PREFIX}-legacy:{legacy}", occupant)
                    pipe.execute()
                    return generation
                except WatchError:
                    continue
        raise SeatError(f"seat {address} kept changing; {occupant} could not take it")

    def watch(self, pipe, address):
        pipe.watch(self.key(address))
        return _occupancy(pipe.hgetall(self.key(address)))

    def occupant(self, address):
        return _occupancy(self.redis.hgetall(self.key(address)))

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
        return self.exit_of(name).get("generation") == self.occupant(seat).generation

    def history(self, address):
        return [json.loads(entry) for entry in self.redis.lrange(f"{self.key(address)}:history", 0, -1)]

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
    ) -> tuple[int, tuple[int, ...]]:
        from scripts.instruction_register.swarm import register_note

        _known(maturity)
        entry = {"occupant": occupant, "text": text, "at": at, "maturity": maturity}
        number = self._write_learned(address, at, _learned_cap(), entry)
        return number, register_note(self, address, number, failed)

    def prune(self, slug: str, at: int) -> dict[str, int]:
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
                return {address: self._write_learned(address, at, cap) for address in sorted(addresses)}
            finally:
                redis.transaction(release, claim)
        raise SeatError("learned note pruning is already running for this swarm")

    def _write_learned(self, address: str, at: int, cap: int, entry: dict[str, Any] | None = None) -> int:
        from redis.exceptions import WatchError

        key = self.key(address, "learned")
        for _ in range(LEARNED_WRITE_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    pipe.watch(key)
                    notes = [_entry(raw) for raw in pipe.lrange(key, 0, -1)]
                    if entry is not None:
                        notes.append(entry)
                    active = [
                        (number, note)
                        for number, note in enumerate(notes)
                        if "retired" not in note and note["maturity"] != CANON
                    ]
                    retiring = active[: max(0, len(active) - cap)]
                    pipe.multi()
                    if entry is not None:
                        pipe.rpush(key, json.dumps(entry))
                        pipe.sadd(self.learned_index(address.rpartition("@")[2]), address)
                    for number, note in retiring:
                        retired = {"by": "cap", "reason": f"AGENTIHOOKS_SEAT_LEARNED_CAP={cap}", "at": at}
                        pipe.lset(key, number, json.dumps({**note, "retired": retired}))
                    pipe.execute()
                    return len(notes) if entry is not None else len(retiring)
                except WatchError:
                    continue
        raise SeatError(f"seat {address} kept changing; learned notes could not be written")

    def learned_index(self, slug: str) -> str:
        """The set of the swarm's seat addresses that hold a learned list."""
        return f"{PREFIX}-learned:{slug}"

    def learned_listed(self, slug: str) -> str:
        """The key marking that a keyspace scan added the swarm's learned seats to its index; without it the next
        scoped read claims that scan again."""
        return f"{self.learned_index(slug)}:listed"

    def learned(self, address: str) -> list[dict[str, Any]]:
        return [_entry(raw) for raw in self.redis.lrange(self.key(address, "learned"), 0, -1)]

    def reindex(self, slug: str, embedder: Embedder | None = None) -> dict[str, tuple[Outcome, ...]]:
        from scripts.instruction_register.swarm import reindex_notes

        return {address: reindex_notes(self, address, embedder) for address in sorted(self._learned_seats(slug))}

    def scoped(self, slug: str, address: str, *, all_seats: bool = False) -> list[dict[str, Any]]:
        selected: list[dict[str, Any]] = []
        learned = re.compile(rf"{re.escape(PREFIX)}:([^:@]+@{re.escape(slug)}):learned")
        keys = [self.key(seat, "learned") for seat in self._learned_seats(slug)]
        seats = {match.group(1) for key in keys if (match := learned.fullmatch(key))}
        for seat in sorted(seats):
            for number, note in enumerate(self.learned(seat), 1):
                if "retired" not in note and (all_seats or seat == address or note["maturity"] in (CANON, "insight")):
                    selected.append({**note, "seat": seat, "number": number})
        return selected

    def _learned_seats(self, slug: str) -> set[str]:
        """The addresses learn recorded for the swarm, with the seats a keyspace scan finds; one caller per rescan
        window claims that scan, marks the index listed and releases the claim only once its seats are added, so a
        failed scan is retried after the claim lapses and notes a writer of an older release adds without the index
        still load."""
        index = self.learned_index(slug)
        listed = self.learned_listed(slug)
        claim = f"{index}:claim"
        if not self.redis.exists(listed) and self.redis.set(claim, 1, nx=True, ex=LEARNED_CLAIM_S):
            pattern = f"{PREFIX}:*@{slug}:learned"
            found: list[str] = list(self.redis.scan_iter(match=pattern, count=SCAN_PAGE))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            seats = [key[len(PREFIX) + 1 : -len(":learned")] for key in found]
            if seats:
                self.redis.sadd(index, *seats)
            with self.redis.pipeline() as pipe:
                pipe.set(listed, 1, ex=LEARNED_RESCAN_S)
                pipe.delete(claim)
                pipe.execute()
        members: set[str] = self.redis.smembers(index)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        return members

    def promote(self, address, number, maturity, by, reason, at):
        """Raise learned note `number` (1 based) on the seat to a higher maturity, keeping who and why."""
        _known(maturity)
        key = self.key(address, "learned")
        raw = self.redis.lindex(key, number - 1) if number > 0 else None
        if raw is None:
            raise SeatError(f"seat {address} has no learned note {number}")
        entry = _entry(raw)
        if MATURITIES.index(maturity) <= MATURITIES.index(entry["maturity"]):
            raise SeatError(f"learned note {number} is already {entry['maturity']}; promote only raises it")
        if not reason.strip():
            raise SeatError("a promotion needs a reason")
        step = {"from": entry["maturity"], "to": maturity, "by": by, "reason": reason, "at": at}
        entry = {**entry, "maturity": maturity, "promotions": [*entry.get("promotions", []), step]}
        self.redis.lset(key, number - 1, json.dumps(entry))
        return entry

    def retire(self, address, number, by, reason, at):
        """Retire learned note `number` (1 based) so no later occupant reads it; its number stays taken."""
        key = self.key(address, "learned")
        raw = self.redis.lindex(key, number - 1) if number > 0 else None
        if raw is None:
            raise SeatError(f"seat {address} has no learned note {number}")
        entry = _entry(raw)
        if "retired" in entry:
            raise SeatError(f"learned note {number} is already retired")
        if not reason.strip():
            raise SeatError("a retirement needs a reason")
        entry = {**entry, "retired": {"by": by, "reason": reason, "at": at}}
        self.redis.lset(key, number - 1, json.dumps(entry))
        return entry

    def checkpoints(self, address: str) -> list[dict[str, Any]]:
        """Every checkpoint of the seat, oldest first; the newest is last."""
        return [_checkpoint_entry(raw) for raw in self.redis.lrange(self.key(address, "checkpoints"), 0, -1)]

    def add_checkpoint(
        self,
        address: str,
        occupant: str,
        at: int,
        asked: str,
        decisions: list[str] | None = None,
        reversed_decisions: list[str] | None = None,
        resolved: list[dict[str, str]] | None = None,
        open_items: list[dict[str, str]] | None = None,
        next_actions: list[str] | None = None,
    ) -> int:
        """Append a checkpoint snapshot for the seat and return its 1 based number."""
        entry = _checkpoint_fields(
            occupant, at, asked, decisions, reversed_decisions, resolved, open_items, next_actions
        )
        return self.redis.rpush(self.key(address, "checkpoints"), json.dumps(entry))

    def update_checkpoint(
        self,
        address: str,
        number: int,
        occupant: str,
        at: int,
        decisions: list[str] | None = None,
        reversed_decisions: list[str] | None = None,
        resolved: list[dict[str, str]] | None = None,
        open_items: list[dict[str, str]] | None = None,
        next_actions: list[str] | None = None,
    ) -> dict[str, Any]:
        """Extend an existing checkpoint's lists, keeping a record of who extended it and when."""
        key = self.key(address, "checkpoints")
        raw = self.redis.lindex(key, number - 1) if number > 0 else None
        if raw is None:
            raise SeatError(f"seat {address} has no checkpoint {number}")
        entry = _checkpoint_entry(raw)
        entry["decisions"].extend(decisions or [])
        entry["reversed"].extend(reversed_decisions or [])
        entry["resolved"].extend(resolved or [])
        entry["open"].extend(open_items or [])
        if next_actions:
            entry["next"] = list(next_actions)
        entry.setdefault("updates", []).append({"by": occupant, "at": at})
        self.redis.lset(key, number - 1, json.dumps(entry))
        return entry

    def resolve_checkpoint_item(
        self, address: str, number: int, item: int, by: str, evidence: str, at: int, linked: int
    ) -> dict[str, Any]:
        """Mark open item `item` (1 based) of checkpoint `number` resolved, with a link to where it was resolved."""
        key = self.key(address, "checkpoints")
        raw = self.redis.lindex(key, number - 1) if number > 0 else None
        if raw is None:
            raise SeatError(f"seat {address} has no checkpoint {number}")
        entry = _checkpoint_entry(raw)
        opens = entry["open"]
        if not 1 <= item <= len(opens):
            raise SeatError(f"checkpoint {number} has no open item {item}")
        target = opens[item - 1]
        if target.get("resolved"):
            raise SeatError(f"checkpoint {number} open item {item} is already resolved")
        if not evidence.strip():
            raise SeatError("a resolution needs evidence")
        resolution = {"by": by, "evidence": evidence, "at": at, "linked_checkpoint": linked}
        opens[item - 1] = {**target, "resolved": resolution}
        entry["resolved"] = [*entry["resolved"], {"text": target["text"], "evidence": evidence}]
        self.redis.lset(key, number - 1, json.dumps(entry))
        return opens[item - 1]


class SwarmCulture:
    """One shared text per swarm, kept apart from the swarm's own keys so it outlives a swarm remove."""

    def __init__(self, redis: Any) -> None:
        self.redis = redis

    def key(self, slug: str) -> str:
        return f"{CULTURE_PREFIX}:{slug}"

    def set(self, slug: str, text: str) -> tuple[Outcome, ...]:
        from scripts.instruction_register.swarm import reindex_culture

        self.redis.set(self.key(slug), text)
        return reindex_culture(self, slug)

    def get(self, slug: str) -> str:
        return self.redis.get(self.key(slug)) or ""

    def add(self, slug: str, text: str, failed: list[Outcome] | None = None) -> str:
        from redis.exceptions import WatchError

        from scripts.instruction_register.swarm import register_culture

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
                except WatchError:
                    continue
        else:
            raise SeatError(f"swarm {slug} culture kept changing; instruction could not be added")
        register_culture(self, slug, line, failed)
        return self.get(slug)


def _known(maturity):
    if maturity not in MATURITIES:
        raise SeatError(f"maturity is one of {', '.join(MATURITIES)}, not {maturity}")


def _entry(raw):
    return {"maturity": DEFAULT_MATURITY, **json.loads(raw)}


def _checkpoint_fields(
    occupant: str,
    at: int,
    asked: str,
    decisions: list[str] | None,
    reversed_decisions: list[str] | None,
    resolved: list[dict[str, str]] | None,
    open_items: list[dict[str, str]] | None,
    next_actions: list[str] | None,
) -> dict[str, Any]:
    return {
        "occupant": occupant,
        "at": at,
        "asked": asked,
        "decisions": list(decisions or []),
        "reversed": list(reversed_decisions or []),
        "resolved": list(resolved or []),
        "open": list(open_items or []),
        "next": list(next_actions or []),
    }


def _checkpoint_entry(raw: str) -> dict[str, Any]:
    return _checkpoint_fields("", 0, "", None, None, None, None, None) | json.loads(raw)


def _occupancy(raw):
    return Occupancy(raw.get("occupant", ""), int(raw.get("generation", 0)))
