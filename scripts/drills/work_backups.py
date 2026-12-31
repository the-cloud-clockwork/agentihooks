from __future__ import annotations

import fnmatch
import gzip
import json
import re
import sqlite3
import zlib
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Self, cast

from scripts.events.nats_payload import COMPRESSED
from scripts.events.record_names import BUCKET, HEADS
from scripts.inbox import record_commands
from scripts.inbox.record_layout import View, head_of, parts_root
from scripts.inbox.records import parts_of

NAME = re.compile(r"(\d{8}T\d{6}Z)-records\.records\.gz")


def milliseconds(value: Any) -> int | None:
    if isinstance(value, datetime):
        return int(value.timestamp() * 1000) if value.tzinfo is not None else None
    if isinstance(value, str):
        try:
            return milliseconds(datetime.fromisoformat(value))
        except ValueError:
            return None
    return value if type(value) is int and value > 0 else None


def change_bound(*values: Any) -> int | None:
    stamps = [milliseconds(value) for value in values]
    return max(cast(list[int], stamps)) if stamps and all(value is not None for value in stamps) else None


def set_interval(path: Path) -> dict[str, int]:
    matched = NAME.fullmatch(path.name)
    if matched is None:
        raise ValueError("a complete records set is required")
    began = datetime.strptime(matched[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    interval = {"started_ms": int(began.timestamp() * 1000), "ended_ms": path.stat().st_mtime_ns // 1_000_000}
    if interval["ended_ms"] < interval["started_ms"]:
        raise ValueError("records set completion precedes its start")
    return interval


def select_set(folder: Path, *, before_ms: int | None = None, after_ms: int | None = None) -> Path:
    if (before_ms is None) == (after_ms is None):
        raise ValueError("exactly one set boundary is required")
    found = list[tuple[int, Path]]()
    for path in folder.glob("*-records.records.gz"):
        interval = set_interval(path)
        if before_ms is not None and interval["ended_ms"] < before_ms:
            found.append((interval["ended_ms"], path))
        elif after_ms is not None and interval["started_ms"] > after_ms:
            found.append((interval["started_ms"], path))
    if not found:
        raise ValueError("no complete records set satisfies the boundary")
    return (max(found) if before_ms is not None else min(found))[1]


def frames(path: Path) -> Iterator[tuple[dict[str, Any], bytes]]:
    prefix = f"$KV.{BUCKET}."
    with gzip.open(path, "rb") as source:
        opened = False
        last = 0
        while line := source.readline():
            head = json.loads(line)
            size = head.get("n")
            if type(size) is not int or size < 0:
                raise ValueError("invalid records frame length")
            if "bucket" in head:
                if opened or head["bucket"] != BUCKET or size:
                    raise ValueError("unexpected or login section")
                opened = True
            elif "end" in head:
                if not opened or head["end"] != BUCKET or size:
                    raise ValueError("invalid records end")
                if type(head.get("cut")) is not int or head["cut"] < last:
                    raise ValueError("invalid records end sequence")
                return
            elif not opened or not head.get("s", "").startswith(prefix):
                raise ValueError("unexpected or login record")
            body = source.read(size)
            if len(body) != size:
                raise ValueError("records frame cut short")
            if "s" in head:
                if type(head.get("q")) is not int or head["q"] <= 0:
                    raise ValueError("invalid records sequence")
                last = max(last, head["q"])
                yield head, body
    raise ValueError("incomplete records set: missing end")


class StoredRecords:
    def __init__(self, path: Path, index: Path | None) -> None:
        if index is not None:
            with index.open("xb"):
                pass
        self.latest_ms = 0
        self.db = sqlite3.connect(":memory:" if index is None else index)
        self.db.execute("PRAGMA journal_mode=OFF")
        self.db.execute("PRAGMA cache_size=-8192")
        self.db.execute("CREATE TABLE frames (name TEXT PRIMARY KEY, q INTEGER, changed INTEGER, value BLOB)")
        prefix = f"$KV.{BUCKET}."
        try:
            with self.db:
                for head, body in frames(path):
                    changed = milliseconds(head.get("t"))
                    self.latest_ms = max(self.latest_ms, changed or 0)
                    value = None if head.get("h", {}).get("KV-Operation") in {"DEL", "PURGE"} else body
                    self.db.execute(
                        "INSERT INTO frames VALUES (?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET "
                        "q=excluded.q, changed=excluded.changed, value=excluded.value WHERE excluded.q > frames.q",
                        (head["s"].removeprefix(prefix), head["q"], changed, value),
                    )
        except BaseException:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    def get(self, key: str) -> bytes | None:
        found = self.db.execute("SELECT value FROM frames WHERE name=?", (key,)).fetchone()
        if found is None or found[0] is None:
            return None
        value = bytes(found[0])
        return zlib.decompress(value[len(COMPRESSED) :]) if value.startswith(COMPRESSED) else value

    def under(self, prefix: str) -> Iterator[str]:
        return (
            row[0]
            for row in self.db.execute(
                "SELECT name FROM frames WHERE name>=? AND name<? AND value IS NOT NULL ORDER BY name",
                (prefix, prefix + "\uffff"),
            )
        )

    def parts(self, names: list[str]) -> dict[str, bytes]:
        return {name: raw for name in names if (raw := self.get(name)) is not None}

    def parts_under(self, root: str, beside: str) -> dict[str, bytes]:
        return self.parts(list(self.under(root + ".")))

    def put(self, key: str, value: bytes, life_s: int = 0, notes: Mapping[str, str] | None = None) -> None:
        raise ValueError("backup records are read only")

    def drop(self, key: str) -> None:
        raise ValueError("backup records are read only")

    def put_part(self, name: str, value: bytes | None, fresh: bool) -> None:
        raise ValueError("backup records are read only")


class Pipeline:
    def __init__(self, store: RecordsSet) -> None:
        self.store = store
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: Any) -> None:
        self.calls.clear()

    def __getattr__(self, name: str) -> Callable[..., Self]:
        if name not in record_commands.READS:
            raise AttributeError(f"read only pipeline: {name}")
        return partial(self._queue, name)

    def _queue(self, name: str, *args: Any, **kwargs: Any) -> Self:
        self.calls.append((name, args, kwargs))
        return self

    def execute(self) -> list[Any]:
        result = [getattr(self.store, name)(*args, **kwargs) for name, args, kwargs in self.calls]
        self.calls.clear()
        return result


class RecordsSet:
    def __init__(self, path: Path, *, index: Path | None = None) -> None:
        self.interval = set_interval(path)
        self.source = StoredRecords(path, index)
        bound = max(self.interval["started_ms"], self.source.latest_ms)
        self.interval["cut_ms"] = bound if bound <= self.interval["ended_ms"] else self.interval["started_ms"]
        self.now = self.interval["ended_ms"]
        self.read_keys: set[str] = set()
        self.validated: set[str] = set()

    def close(self) -> None:
        self.source.close()

    def reset_changes(self) -> None:
        self.read_keys.clear()

    def last_change(self) -> int | None:
        times = [self.changed_ms(key) for key in self.read_keys if self.source.get(head_of(key)) is not None]
        return max(cast(list[int], times)) if times and all(value is not None for value in times) else None

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name not in record_commands.READS:
            raise AttributeError(f"read only backup: {name}")
        return partial(self._command, name)

    def _command(self, name: str, *args: Any, **kwargs: Any) -> Any:
        for key in record_commands.keys_in(name, args, kwargs):
            self.read_keys.add(key)
            self.validate_parts(key)
        return record_commands.COMMANDS[name](View(self.source, self.now), *args, **kwargs)

    def validate_parts(self, key: str) -> None:
        if key in self.validated:
            return
        raw = self.source.get(head_of(key))
        state = cast(dict[str, Any], json.loads(raw) if raw is not None else {})
        if "g" not in state:
            return
        root = parts_root(key, state["g"])
        parts = {
            name.removeprefix(root + "."): json.loads(raw) for name, raw in self.source.parts_under(root, "").items()
        }
        if state["t"] == "string" or "a" in state:
            wanted = range(state.get("a", 0), state.get("z", state.get("n", 0)))
            missing = any(str(number) not in parts for number in wanted)
        else:
            rows = {name: row for name, row in parts.items() if "~" not in name[1:]}
            missing = sum(len(row) for row in rows.values() if row) != state["n"]
            missing |= any(
                f"{name}~{number}" not in parts
                for name, row in rows.items()
                for value in cast(dict[str, Any], row or {}).values()
                if isinstance(value, list) and value
                for number in range(cast(list[int], value)[0])
            )
        if missing:
            raise ValueError("incomplete backup: missing record parts")
        self.validated.add(key)

    def changed_ms(self, key: str) -> int | None:
        head = head_of(key)
        raw = self.source.get(head)
        if raw is None:
            return None
        state = json.loads(raw)
        prefix = parts_root(key, state["g"]) + "." if "g" in state else head + "."
        found = self.source.db.execute(
            "SELECT MAX(changed), COUNT(*), COUNT(changed) FROM frames WHERE "
            "(name=? OR (name>=? AND name<?)) AND value IS NOT NULL",
            (head, prefix, prefix + "\uffff"),
        ).fetchone()
        assert found is not None
        return found[0] if found[1] and found[1] == found[2] else None

    def scan_iter(self, *, match: str) -> Iterator[str]:
        fixed = re.split(r"[*?\[]", match, maxsplit=1)[0]
        prefix = head_of(fixed.removesuffix(":")) + "." if fixed.endswith(":") else HEADS + "."
        for name in self.source.under(prefix):
            key = ":".join(parts_of(name)[1:])
            if fnmatch.fnmatchcase(key, match) and View(self.source, self.now).entry(key).body is not None:
                yield key

    def pipeline(self, *, transaction: bool = False) -> Pipeline:
        return Pipeline(self)
