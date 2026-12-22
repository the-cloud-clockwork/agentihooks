"""How one Redis key is laid out in records.

A key has one head record with its type, its end and, while it is small, its value. A larger value is split: a hash into
one record per field, a set or sorted set into BUCKETS records by a hash of the member, a list or stream into one record
per element by index, a string into pieces. Every write rewrites the head, so the head's revision stands for the whole
key. The parts of one value share a generation, so replacing or dropping a value writes only the head, and parts whose
generation no head names are left for the sweep.
"""

import json
import math
import uuid
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from redis.exceptions import ResponseError

from scripts.inbox.records import key_of, token

STRING, HASH, LIST, SET, ZSET, STREAM, NONE = "string", "hash", "list", "set", "zset", "stream", "none"
WRONG_TYPE = "WRONGTYPE Operation against a key holding the wrong kind of value"
HEADS, PARTS = "k", "p"
INLINE_BYTES = 64 * 1024
INLINE_ITEMS = 400
STRING_BYTES = 700 * 1024
PIECE = 512 * 1024
BUCKETS = 256
LONGEST_TOKEN = 120
DROPPED_AT_ONCE = 100
READ_WHOLE = 1000


class Source(Protocol):
    def get(self, key: str) -> bytes | None: ...

    def put(self, key: str, value: bytes, life_s: int = 0) -> None: ...

    def drop(self, key: str) -> None: ...

    def parts(self, names: list[str]) -> dict[str, bytes]: ...

    def parts_under(self, root: str) -> dict[str, bytes]: ...

    def put_part(self, name: str, value: bytes | None) -> None: ...


def head_of(key: str) -> str:
    return f"{HEADS}.{key_of(*key.split(':'))}"


def parts_root(key: str, generation: str) -> str:
    return f"{PARTS}.{key_of(*key.split(':'))}.{generation}"


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _new_generation() -> str:
    return uuid.uuid4().hex[:12]


def _large(value: Any, items: int) -> bool:
    return items > INLINE_ITEMS or len(_json(value)) > INLINE_BYTES


class Parts:
    """The parts of one split value: read once, written back when the step ends."""

    def __init__(self, source: Source, key: str, generation: str) -> None:
        self.source, self.root = source, parts_root(key, generation)
        self.generation = generation
        self.held: dict[str, Any] = {}
        self.changed: set[str] = set()
        self.whole = False

    def load(self, names: Iterable[str]) -> None:
        if self.whole:
            return
        wanted = {f"{self.root}.{name}": name for name in names if name not in self.held}
        found = self.source.parts([*wanted]) if wanted else {}
        for full, name in wanted.items():
            self.held[name] = json.loads(found[full]) if full in found else None

    def load_all(self) -> None:
        if self.whole:
            return
        for full, raw in self.source.parts_under(self.root).items():
            self.held.setdefault(full.removeprefix(f"{self.root}."), json.loads(raw))
        self.whole = True

    def write(self, name: str, value: Any) -> None:
        self.held[name] = value
        self.changed.add(name)

    def flush(self) -> None:
        for name in sorted(self.changed):
            value = self.held[name]
            self.source.put_part(f"{self.root}.{name}", None if value is None else _json(value))


class Table:
    """The members of a hash, set or sorted set with their values."""

    def __init__(self, source: Source, key: str, kind: str, state: Mapping[str, Any]) -> None:
        self.source, self.key, self.kind = source, key, kind
        self.inline: dict[str, Any] | None = dict(state["v"]) if "v" in state else None
        self.count = int(state.get("n", 0))
        self.parts = Parts(source, key, state["g"]) if self.inline is None else None

    def _part(self, member: str) -> str:
        if self.kind != HASH:
            return f"{zlib.crc32(member.encode()) % BUCKETS:x}"
        name = token(member)
        return name if len(name) <= LONGEST_TOKEN else f"~{uuid.uuid5(uuid.NAMESPACE_OID, member).hex}"

    def __len__(self) -> int:
        return len(self.inline) if self.inline is not None else self.count

    def some(self, members: Iterable[str]) -> dict[str, Any]:
        """The given members that are held, with their values."""
        wanted = [*dict.fromkeys(members)]
        if self.parts is None:
            inline = self.inline or {}
            return {member: inline[member] for member in wanted if member in inline}
        self.parts.load(self._part(member) for member in wanted)
        rows = ((member, self.parts.held.get(self._part(member)) or {}) for member in wanted)
        return {member: row[member] for member, row in rows if member in row}

    def all(self) -> dict[str, Any]:
        if self.parts is None:
            return dict(self.inline or {})
        self.parts.load_all()
        return {member: value for row in self.parts.held.values() if row for member, value in row.items()}

    def update(self, values: Mapping[str, Any]) -> int:
        """Write values; how many of their members are new."""
        added = len(values.keys() - self.some(values).keys())
        if self.inline is not None:
            self.inline.update(values)
            if _large(self.inline, len(self.inline)):
                self._split()
            return added
        for member, value in values.items():
            self._change(member, {member: value})
        self.count += added
        return added

    def remove(self, members: Iterable[str]) -> int:
        gone = self.some(members)
        for member in gone:
            if self.inline is not None:
                del self.inline[member]
            else:
                self._change(member, {})
                self.count -= 1
        return len(gone)

    def _change(self, member: str, value: dict[str, Any]) -> None:
        parts = cast(Parts, self.parts)
        name = self._part(member)
        row = {**(parts.held.get(name) or {})}
        row.pop(member, None)
        parts.write(name, {**row, **value} or None)

    def _split(self) -> None:
        values, self.inline = self.inline or {}, None
        self.parts = Parts(self.source, self.key, _new_generation())
        self.parts.whole = True
        self.count = len(values)
        for member, value in values.items():
            self._change(member, {member: value})

    def state(self) -> dict[str, Any]:
        if self.parts is None:
            return {"v": self.inline}
        return {"g": self.parts.generation, "n": self.count}


class Items:
    """The elements of a list or stream in order."""

    def __init__(self, source: Source, key: str, state: Mapping[str, Any]) -> None:
        self.source, self.key = source, key
        self.inline: list[Any] | None = [*state["v"]] if "v" in state else None
        self.first, self.after = int(state.get("a", 0)), int(state.get("z", 0))
        self.parts = Parts(source, key, state["g"]) if self.inline is None else None

    def __len__(self) -> int:
        return len(self.inline) if self.inline is not None else self.after - self.first

    def cut(self, start: int, stop: int) -> list[Any]:
        """The elements from start up to stop, both counted from the first."""
        start, stop = max(start, 0), min(stop, len(self))
        if self.parts is None:
            return (self.inline or [])[start:stop]
        if stop - start > READ_WHOLE:
            self.parts.load_all()
        names = [f"{self.first + index}" for index in range(start, stop)]
        self.parts.load(names)
        return [self.parts.held[name] for name in names]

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
        self.first -= len(values)
        for offset, value in enumerate(values):
            cast(Parts, self.parts).write(f"{self.first + offset}", value)

    def change(self, index: int, value: Any) -> None:
        if self.inline is not None:
            self.inline[index] = value
            return self._split_if_large()
        cast(Parts, self.parts).write(f"{self.first + index}", value)

    def keep(self, start: int, stop: int) -> None:
        """Leave only the elements from start up to stop. Few dropped parts go now, many are left for the sweep."""
        start, stop = max(start, 0), min(stop, len(self))
        if self.parts is None:
            self.inline = (self.inline or [])[start:stop]
            return
        first, after = self.first + start, self.first + max(stop, start)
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
        self.parts = Parts(self.source, self.key, _new_generation())
        self.parts.whole = True
        self.first = self.after = 0
        self.append(values)

    def state(self) -> dict[str, Any]:
        if self.parts is None:
            return {"v": self.inline}
        return {"g": self.parts.generation, "a": self.first, "z": self.after}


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
            self.value = "".join(self.parts.held[name] for name in names)
        return self.value or ""

    def write(self, value: str) -> None:
        self.value, self.parts, self.pieces = value, None, 0
        if len(value.encode()) <= STRING_BYTES:
            return
        self.parts = Parts(self.source, self.key, _new_generation())
        for start in range(0, len(value), PIECE):
            self.parts.write(f"{self.pieces}", value[start : start + PIECE])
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
    """What one step sees and changes. Nothing is stored before flush."""

    source: Source
    now: int
    entries: dict[str, Entry] = field(default_factory=dict[str, Entry])

    def entry(self, key: str) -> Entry:
        if key not in self.entries:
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
            raise ResponseError(WRONG_TYPE)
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
            self.source.put(head_of(key), _json({**head, "m": entry.marks} if entry.marks else head), life_s)
