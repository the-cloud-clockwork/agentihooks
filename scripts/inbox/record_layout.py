"""How one Redis key is laid out in records.

A key has one head record with its type, its end and, while it is small, its value. A larger value is split: a hash into
one record per field, a set or sorted set into BUCKETS records by a hash of the member, a list or stream into one record
per element by index, a string into pieces, as is a field longer than PIECE. Every write rewrites the head, so the head's
revision stands for the whole key. The parts of one value share a generation, so replacing or dropping a value writes only
the head, and parts whose generation no head names are left for the sweep. A new generation is unseen until its head is
stored, so its parts may be stored before the step and a step has no limit on them.
"""

import json
import math
import secrets
import uuid
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from scripts.events.record_names import HEADS, PARTS, bucket_of, token
from scripts.inbox.records import key_of
from scripts.storage.redis_backend import redis

STRING, HASH, LIST, SET, ZSET, STREAM, NONE = "string", "hash", "list", "set", "zset", "stream", "none"
WRONG_TYPE = "WRONGTYPE Operation against a key holding the wrong kind of value"
TWO_BUCKETS = "CROSSSLOT the login keys and the swarm's other keys are in two NATS buckets, so no step may use both"
KIND, ENDS = "AgentiHooks-Kind", "AgentiHooks-Ends"
INLINE_BYTES = 64 * 1024
INLINE_ITEMS = 400
STRING_BYTES = 700 * 1024
PIECE = 512 * 1024
PIECE_MARK = "~"
BUCKETS = 256
LONGEST_TOKEN = 120
DROPPED_AT_ONCE = 100
READ_WHOLE = 1000
REWRITTEN_KEPT = 64


class Source(Protocol):
    def get(self, key: str) -> bytes | None: ...

    def put(self, key: str, value: bytes, life_s: int = 0, notes: Mapping[str, str] | None = None) -> None: ...

    def drop(self, key: str) -> None: ...

    def parts(self, names: list[str]) -> dict[str, bytes]: ...

    def parts_under(self, root: str, beside: str) -> dict[str, bytes]: ...

    def put_part(self, name: str, value: bytes | None, fresh: bool) -> None: ...


def head_of(key: str) -> str:
    return f"{HEADS}.{key_of(*key.split(':'))}"


def parts_root(key: str, generation: str) -> str:
    return f"{PARTS}.{key_of(*key.split(':'))}.{generation}"


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _large(value: Any, items: int) -> bool:
    return items > INLINE_ITEMS or len(_json(value)) > INLINE_BYTES


def _cut(value: str) -> list[str]:
    return [value[start : start + PIECE] for start in range(0, len(value), PIECE)]


def _piece_count(stored: Any) -> int:
    """How many pieces a member's value was cut into, 0 when its row holds the value itself."""
    return cast("list[int]", stored)[0] if isinstance(stored, list) else 0


class Parts:
    """The parts of one split value: read once, written back when the step ends."""

    def __init__(self, source: Source, key: str, generation: str = "") -> None:
        """Without a generation the parts are of a new one, which holds nothing yet."""
        self.source, self.fresh = source, not generation
        self.generation = generation or secrets.token_hex(6)
        self.head, self.root = head_of(key), parts_root(key, self.generation)
        self.held: dict[str, Any] = {}
        self.changed: set[str] = set()
        self.whole = self.fresh

    def missing(self, names: Iterable[str]) -> dict[str, str]:
        """The stored name of each of names that was not read yet."""
        return {} if self.whole else {f"{self.root}.{name}": name for name in names if name not in self.held}

    def take(self, wanted: Mapping[str, str], found: Mapping[str, bytes]) -> None:
        for full, name in wanted.items():
            self.held[name] = json.loads(found[full]) if full in found else None

    def load(self, names: Iterable[str]) -> None:
        if wanted := self.missing(names):
            self.take(wanted, self.source.parts([*wanted]))

    def load_all(self) -> None:
        if self.whole:
            return
        for full, raw in self.source.parts_under(self.root, self.head).items():
            self.held.setdefault(full.removeprefix(f"{self.root}."), json.loads(raw))
        self.whole = True

    def write(self, name: str, value: Any) -> None:
        self.held[name] = value
        self.changed.add(name)

    def flush(self) -> None:
        for name in sorted(self.changed):
            value = self.held[name]
            if value is not None or not self.fresh:
                self.source.put_part(f"{self.root}.{name}", None if value is None else _json(value), self.fresh)


class Table:
    """The members of a hash, set or sorted set with their values."""

    def __init__(self, source: Source, key: str, kind: str, state: Mapping[str, Any]) -> None:
        self.source, self.key, self.kind = source, key, kind
        self.inline: dict[str, Any] | None = dict(state["v"]) if "v" in state else None
        self.count = int(state.get("n", 0))
        self.parts = Parts(source, key, state["g"]) if self.inline is None else None

    def part_of(self, member: str) -> str:
        if self.kind != HASH:
            return f"{zlib.crc32(member.encode()) % BUCKETS:x}"
        name = token(member)
        return name if len(name) <= LONGEST_TOKEN else f"~{uuid.uuid5(uuid.NAMESPACE_OID, member).hex}"

    def __len__(self) -> int:
        return len(self.inline) if self.inline is not None else self.count

    def some(self, members: Iterable[str]) -> dict[str, Any]:
        """The given members that are held, with their values."""
        return self._joined(self._rows(members))

    def _rows(self, members: Iterable[str]) -> dict[str, Any]:
        wanted = [*dict.fromkeys(members)]
        if self.parts is None:
            inline = self.inline or {}
            return {member: inline[member] for member in wanted if member in inline}
        self.parts.load(self.part_of(member) for member in wanted)
        rows: dict[str, dict[str, Any]] = {}
        for member in wanted:
            rows[member] = self.parts.held.get(self.part_of(member)) or {}
        return {member: row[member] for member, row in rows.items() if member in row}

    def all(self) -> dict[str, Any]:
        if self.parts is None:
            return dict(self.inline or {})
        self.parts.load_all()
        rows = (row for name, row in self.parts.held.items() if row and PIECE_MARK not in name[1:])
        return self._joined({member: value for row in rows for member, value in row.items()})

    def _joined(self, found: dict[str, Any]) -> dict[str, Any]:
        """found with each long value read from its pieces; the row of a long value holds how many there are."""
        long = {
            member: self._pieces(member, count) for member, value in found.items() if (count := _piece_count(value))
        }
        if long and self.parts is not None:
            self.parts.load(name for names in long.values() for name in names)
            held = self.parts.held
            found |= {member: "".join(held.get(name) or "" for name in names) for member, names in long.items()}
        return found

    def _pieces(self, member: str, count: int) -> list[str]:
        return [f"{self.part_of(member)}{PIECE_MARK}{number}" for number in range(count)]

    def update(self, values: Mapping[str, Any]) -> int:
        """Write values; how many of their members are new."""
        added = len(values.keys() - self._rows(values).keys())
        if self.inline is not None:
            self.inline.update(values)
            if _large(self.inline, len(self.inline)):
                self._split()
            return added
        for member, value in values.items():
            self._change(member, value)
        self.count += added
        return added

    def remove(self, members: Iterable[str]) -> int:
        gone = self._rows(members)
        for member in gone:
            if self.inline is not None:
                del self.inline[member]
            else:
                self._change(member, None)
                self.count -= 1
        return len(gone)

    def _change(self, member: str, value: Any) -> None:
        """Write one member of a split value, or take it out for None."""
        parts = cast(Parts, self.parts)
        name = self.part_of(member)
        row: dict[str, Any] = {**(parts.held.get(name) or {})}
        old = row.pop(member, None)
        pieces = _cut(value) if isinstance(value, str) and len(value) > PIECE else []
        for piece, text in zip(self._pieces(member, len(pieces)), pieces):
            parts.write(piece, text)
        for piece in self._pieces(member, _piece_count(old))[len(pieces) :]:
            parts.write(piece, None)
        if value is not None:
            row[member] = [len(pieces)] if pieces else value
        parts.write(name, row or None)

    def _split(self) -> None:
        values, self.inline = self.inline or {}, None
        self.parts = Parts(self.source, self.key)
        self.count = len(values)
        for member, value in values.items():
            self._change(member, value)

    def state(self) -> dict[str, Any]:
        if self.parts is None:
            return {"v": self.inline}
        return {"g": self.parts.generation, "n": self.count}


class Items:
    """The elements of a list or stream in order.

    While its head names the same edition, an element of a split one never got another value, except the elements the
    head names as rewritten, in order. A name that may be used for another element begins a new edition. An older
    release leaves the edition out of the heads it writes, so the next change begins one."""

    def __init__(self, source: Source, key: str, state: Mapping[str, Any]) -> None:
        self.source, self.key = source, key
        self.inline: list[Any] | None = [*state["v"]] if "v" in state else None
        self.first, self.after = int(state.get("a", 0)), int(state.get("z", 0))
        self.parts = Parts(source, key, state["g"]) if self.inline is None else None
        self.edition, *self.rewritten = cast(list[str], state.get("e") or [""])

    def __len__(self) -> int:
        return len(self.inline) if self.inline is not None else self.after - self.first

    def _new_edition(self) -> None:
        self.edition, self.rewritten = secrets.token_hex(4), []

    def cut(self, start: int, stop: int) -> list[Any]:
        """The elements from start up to stop, both counted from the first. Many of them are read in one listing, which
        reads every element, so only when they are most of the value."""
        start, stop = max(start, 0), min(stop, len(self))
        if self.parts is None:
            return (self.inline or [])[start:stop]
        names = [f"{self.first + index}" for index in range(start, stop)]
        if len(self.parts.missing(names)) > max(READ_WHOLE, len(self) // 2):
            self.parts.load_all()
        self.parts.load(names)
        return [self.parts.held.get(name) for name in names]

    def append(self, values: list[Any]) -> None:
        if self.inline is not None:
            self.inline += values
            return self._split_if_large()
        for value in values:
            cast(Parts, self.parts).write(f"{self.after}", value)
            self.after += 1

    def prepend(self, values: list[Any]) -> None:
        if self.inline is not None:
            self.inline = [*values, *self.inline]
            return self._split_if_large()
        self._new_edition()
        self.first -= len(values)
        for offset, value in enumerate(values):
            cast(Parts, self.parts).write(f"{self.first + offset}", value)

    def change(self, index: int, value: Any) -> None:
        if self.inline is not None:
            self.inline[index] = value
            return self._split_if_large()
        cast(Parts, self.parts).write(f"{self.first + index}", value)
        self.rewritten.append(f"{self.first + index}")
        if len(self.rewritten) > REWRITTEN_KEPT:
            self._new_edition()

    def keep(self, start: int, stop: int) -> None:
        """Leave only the elements from start up to stop. Few dropped parts go now, many are left for the sweep."""
        start, stop = max(start, 0), min(stop, len(self))
        if self.parts is None:
            self.inline = (self.inline or [])[start:stop]
            return
        first, after = self.first + start, self.first + max(stop, start)
        if after < self.after:
            self._new_edition()
        dropped = [*range(self.first, first), *range(after, self.after)]
        for index in dropped if len(dropped) <= DROPPED_AT_ONCE else ():
            self.parts.write(f"{index}", None)
        self.first, self.after = first, after

    def replace(self, values: list[Any]) -> None:
        self.inline, self.parts, self.first, self.after = [*values], None, 0, 0
        self._split_if_large()

    def _split_if_large(self) -> None:
        if not _large(self.inline, len(self.inline or [])):
            return
        values, self.inline = self.inline or [], None
        self.parts = Parts(self.source, self.key)
        self.first = self.after = 0
        self.append(values)

    def state(self) -> dict[str, Any]:
        if self.parts is None:
            return {"v": self.inline}
        if not self.edition:
            self._new_edition()
        return {"g": self.parts.generation, "a": self.first, "z": self.after, "e": [self.edition, *self.rewritten]}


class Text:
    def __init__(self, source: Source, key: str, state: Mapping[str, Any]) -> None:
        self.source, self.key = source, key
        self.parts = None if "v" in state else Parts(source, key, state["g"])
        self.pieces = int(state.get("n", 0))
        self.value: str | None = state.get("v")

    def __len__(self) -> int:
        return 1

    def read(self) -> str:
        if self.value is None and self.parts is not None:
            names = [f"{number}" for number in range(self.pieces)]
            self.parts.load(names)
            self.value = "".join(self.parts.held.get(name) or "" for name in names)
        return self.value or ""

    def write(self, value: str) -> None:
        self.value, self.parts, self.pieces = value, None, 0
        if len(value.encode()) <= STRING_BYTES:
            return
        self.parts = Parts(self.source, self.key)
        for piece in _cut(value):
            self.parts.write(f"{self.pieces}", piece)
            self.pieces += 1

    def state(self) -> dict[str, Any]:
        return {"v": self.value} if self.parts is None else {"g": self.parts.generation, "n": self.pieces}


Body = Table | Items | Text


def body(source: Source, key: str, kind: str, state: Mapping[str, Any]) -> Body:
    if kind in (HASH, SET, ZSET):
        return Table(source, key, kind, state)
    return Text(source, key, state) if kind == STRING else Items(source, key, state)


def empty(source: Source, key: str, kind: str) -> Body:
    return body(source, key, kind, {"v": "" if kind == STRING else {} if kind in (HASH, SET, ZSET) else []})


@dataclass
class Entry:
    kind: str
    body: Body | None
    ends: int = 0
    marks: dict[str, Any] = field(default_factory=dict[str, Any])
    changed: bool = False


@dataclass
class View:
    """What one step sees and changes. Nothing is stored before flush. With a bucket it holds the keys of that one."""

    source: Source
    now: int
    entries: dict[str, Entry] = field(default_factory=dict[str, Entry])
    bucket: str = ""

    def entry(self, key: str) -> Entry:
        if key not in self.entries:
            if self.bucket and bucket_of(key) != self.bucket:
                raise redis.ResponseError(TWO_BUCKETS)
            self.entries[key] = self._read(key)
        return self.entries[key]

    def _read(self, key: str) -> Entry:
        raw = self.source.get(head_of(key))
        found: dict[str, Any] = json.loads(raw) if raw is not None else {}
        if not found or found["x"] and found["x"] <= self.now:
            return Entry(NONE, None)
        return Entry(found["t"], body(self.source, key, found["t"], found), found["x"], found.get("m") or {})

    def held(self, key: str, kind: str) -> Any:
        """The body under key, None when there is none; a key of another type is refused."""
        entry = self.entry(key)
        if entry.kind not in (NONE, kind):
            raise redis.ResponseError(WRONG_TYPE)
        return entry.body

    def opened(self, key: str, kind: str) -> Any:
        """The body under key to change, a new empty one when there is none."""
        found = self.held(key, kind)
        entry = self.entry(key)
        entry.changed = True
        if found is None:
            entry.kind, entry.body, entry.ends, entry.marks = kind, empty(self.source, key, kind), 0, {}
        return entry.body

    def drop(self, key: str) -> None:
        entry = self.entry(key)
        entry.changed = entry.changed or entry.kind != NONE
        entry.kind, entry.body, entry.ends, entry.marks = NONE, None, 0, {}

    def settle(self, key: str) -> None:
        """A container that holds nothing is no key; a stream stays, with the last id it gave."""
        entry = self.entry(key)
        if entry.body is not None and entry.kind != STREAM and not len(entry.body):
            self.drop(key)

    def flush(self) -> None:
        for key, entry in self.entries.items():
            if not entry.changed:
                continue
            if entry.body is None:
                self.source.drop(head_of(key))
                continue
            parts = entry.body.parts
            if parts is not None:
                parts.flush()
            head = {"t": entry.kind, "x": entry.ends, **entry.body.state()}
            life_s = math.ceil(max(entry.ends - self.now, 1) / 1000) + 1 if entry.ends else 0
            raw = _json({**head, "m": entry.marks} if entry.marks else head)
            self.source.put(head_of(key), raw, life_s, {KIND: entry.kind, ENDS: str(entry.ends)})
