import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from sqlite3 import Connection
from typing import Any, cast

from .rows import TABLES, children, encode

# an index condition that names the value column would end in place updates of every row of the table
CREW = f"parent='{encode(['_meta', 'members'])}'"
CLAIMS = """(parent LIKE '%,"claims"]' OR (key='"claims"' AND kind='value'))"""
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS row_changes (slug TEXT, generation INTEGER, paths TEXT, PRIMARY KEY(slug,generation));\n"
    + "".join(f"CREATE INDEX IF NOT EXISTS {table}_parent ON {table}(slug,parent);\n" for table in TABLES)
    + f"CREATE INDEX IF NOT EXISTS fields_claims ON fields(slug,path) WHERE {CLAIMS};\n"
    + f"CREATE INDEX IF NOT EXISTS fields_crew ON fields(slug,position) WHERE {CREW};\n"
)
RECORD = "INSERT INTO row_changes VALUES (?, ?, ?)"
PRUNE = "DELETE FROM row_changes WHERE slug=? AND generation<=?"
CHANGES = (
    "SELECT generation, paths FROM row_changes WHERE slug=? AND generation>? AND generation<=? ORDER BY generation"
)
ROOT = "[]"
PATHS_KEPT = 5000
CHUNK = 5000
LEDGERS_KEPT = 4
ABSENT: Any = object()
HELD: "dict[str, KeptParts]" = {}
GUARD = threading.Lock()


@dataclass
class Ahead:
    """The rows one change reached, read together: the stored row of each path looked up, and the child rows of the
    root, of each container the change names, of each that lost a child and of each list with a changed plain
    element."""

    looked: set[str]
    stored: dict[str, tuple[Any, ...]]
    below: dict[str, list[tuple[Any, ...]]]


def record(connection: Connection, slug: str, generation: int, paths: list, kept: int) -> None:
    stored = encode(sorted(paths)) if len(paths) <= PATHS_KEPT else "null"
    connection.execute(RECORD, (slug, generation, stored))
    connection.execute(PRUNE, (slug, generation - kept))


def changed_paths(connection: Connection, slug: str, since: int, generation: int, kept: int) -> set | None:
    if generation - since > kept:
        return None
    rows = connection.execute(CHANGES, (slug, since, generation)).fetchall()
    if [row[0] for row in rows] != list(range(since + 1, generation + 1)):
        return None
    recorded = [json.loads(paths) for _, paths in rows]
    if None in recorded:
        return None
    return {path for paths in recorded for path in paths}


def part_names(paths: set[str]) -> set[str] | None:
    """The top level parts that paths lie in, those of `_meta` as `_meta.name`; None when a path is above them. The
    events log keeps no paths, so it always counts as touched."""
    names = {"_meta.events"}
    for path in paths:
        parts = json.loads(path)
        if not parts or parts == ["_meta"]:
            return None
        names.add(f"_meta.{parts[1]}" if parts[0] == "_meta" else parts[0])
    return names


class KeptParts:
    """Holds each part a repository read gave and reads it again only after a write touched it."""

    def __init__(self, repository: Any) -> None:
        self.repository, self.lock = repository, threading.Lock()
        self.held: dict[str, tuple[int, Any]] = {}

    def read(self, slug: str, *keys: str) -> dict[str, Any]:
        """The parts keys name; rows are refreshed after the plain values are read, so no part is older than the
        revision returned with it."""
        with self.lock:
            known = {key: self.held[key] for key in keys if key in self.held}
        labels = {label for label, _ in known.values()} or {0}
        written = {label: self.repository.touched_parts(slug, label) for label in labels}
        generation = min(newest for newest, _ in written.values())
        stale = [key for key in keys if key not in known or self._touched(key, written[known[key][0]][1])]
        by_row = [key for key in stale if key in known and self._by_row(known[key][1], written[known[key][0]][1])]
        parts = {key: value for key, (_, value) in known.items() if key not in stale}
        parts.update(self._whole(slug, [key for key in stale if key not in by_row]))
        rows = {key: self.repository.refreshed_part(slug, key, *known[key]) for key in by_row}
        rows.update(self._whole(slug, [key for key, part in rows.items() if part is None]))
        parts.update(rows)
        parts = {key: parts[key] for key in keys}
        with self.lock:
            for key, value in parts.items():
                if key not in self.held or self.held[key][0] <= generation:
                    self.held[key] = generation, value
        return joined(parts)

    def _whole(self, slug: str, keys: list[str]) -> dict[str, Any]:
        found: dict[str, Any] = self.repository.read(slug, *keys) if keys else {}
        return {key: part_of(found, key) for key in keys}

    @staticmethod
    def _by_row(value: Any, changed: set[str] | None) -> bool:
        return changed is not None and isinstance(value, (dict, list))

    @staticmethod
    def _touched(key: str, changed: set[str] | None) -> bool:
        return changed is None or key in changed


def part_of(found: dict[str, Any], key: str) -> Any:
    name, _, item = key.partition(".")
    value = found.get(name, ABSENT)
    return value.get(item, ABSENT) if item and value is not ABSENT else value


def joined(parts: dict[str, Any]) -> dict[str, Any]:
    whole: dict[str, Any] = {}
    for key, value in parts.items():
        name, _, item = key.partition(".")
        place = whole.setdefault(name, {}) if item else whole
        if value is not ABSENT:
            place[item or name] = value
    return whole


def read_kept(repository: Any, slug: str, *keys: str) -> dict[str, Any]:
    """What the repository's read gives for keys, from the parts this process holds for the ledger."""
    with GUARD:
        held = HELD.pop(slug, None)
        if held is None or held.repository is not repository:
            held = KeptParts(repository)
        HELD[slug] = held
        while len(HELD) > LEDGERS_KEPT:
            HELD.pop(next(iter(HELD)))
    return held.read(slug, *keys)


def touched(paths: set) -> set:
    above = set(paths)
    for path in paths:
        parts = json.loads(path)
        above.update(encode(parts[:depth]) for depth in range(len(parts)))
    return above


def child_rows(connection: Connection, slug: str, parent: str) -> list[tuple[Any, ...]]:
    """The path, key, position, kind and value of each stored child of parent, in their stored order."""
    return rows_below(connection, slug, {parent})[parent]


def rows_below(connection: Connection, slug: str, parents: set[str]) -> dict[str, list[tuple[Any, ...]]]:
    """The child rows of each of parents, as ``child_rows`` gives them, read in one query per CHUNK parents."""
    below: dict[str, list[tuple[Any, ...]]] = {parent: [] for parent in parents}
    for parent, *row in batched(connection, slug, "parent, path, key, position, kind, value", "parent", parents):
        below[parent].append(tuple(row))
    return {parent: sorted(rows, key=lambda row: row[2]) for parent, rows in below.items()}


def build(
    connection: Connection,
    slug: str,
    path: str,
    old: Any,
    dirty: set[str],
    changed: set[str] | None = None,
    ahead: Ahead | None = None,
) -> list[tuple[Any, Any]]:
    """The children of the container at path as stored now, reusing each child of its old value that no change
    reached; given the changed paths, an object child rereads only the keys they reach."""
    known: dict[str, Any] = {encode(parts): child for child, parts, *_ in children(old, json.loads(path), None)}
    items: list[tuple[Any, Any]] = []
    for child, key, _, child_kind, value in below(connection, slug, path, ahead):
        item: Any = None
        if child_kind == "value":
            item = json.loads(value)
        elif child in dirty:
            held = known.get(child)
            if changed is not None:
                item = reused(connection, slug, child, child_kind, held, beneath(changed, child), ahead)
            if item is None:
                pairs = build(connection, slug, child, held, dirty, changed, ahead)
                item = [entry for _, entry in pairs] if child_kind == "array" else dict(pairs)
        else:
            item = known[child]
        items.append((json.loads(key), item))
    return items


def reused(
    connection: Connection, slug: str, path: str, kind: str, old: Any, paths: set[str], ahead: Ahead | None = None
) -> Any:
    """The container at path as stored now, rereading only the children paths reach; None when the caller must reread
    every child."""
    if kind == "object" and isinstance(old, dict):
        return patched(connection, slug, path, cast(dict[str, Any], old), paths, ahead)
    if kind == "array" and isinstance(old, list):
        return relisted(connection, slug, path, cast(list[Any], old), paths, ahead)
    return None


def patched(
    connection: Connection,
    slug: str,
    path: str,
    old: dict[str, Any],
    paths: set[str],
    ahead: Ahead | None = None,
) -> dict[str, Any] | None:
    """The object at path as stored now, rereading only the keys paths reach in their stored order; None when the
    object itself changed, a reached key is gone or a new key is stored anywhere but last, so the caller rereads
    every key."""
    if path in paths:
        return None
    depth, dirty, item = len(json.loads(path)), touched(paths), dict(old)
    wanted = {encode(json.loads(changed)[: depth + 1]) for changed in paths}
    stored = looked_up(connection, slug, wanted, ahead)
    reached: list[tuple[str, Any]] = [(child, stored.get(child)) for child in wanted]
    if any(row is None for _, row in reached):
        return None
    order = {key: index for index, key in enumerate(old)}
    for child, row in sorted(reached, key=lambda pair: pair[1][0]):
        key: str = json.loads(child)[-1]
        if order.get(key, len(item)) != row[0]:
            return None
        held: Any = old.get(key)
        under = beneath(paths, child)
        nested = reused(connection, slug, child, row[1], held, under, ahead)
        if row[1] == "value":
            item[key] = json.loads(row[2])
        elif nested is not None:
            item[key] = nested
        else:
            pairs = build(connection, slug, child, held, dirty, paths, ahead)
            item[key] = [entry for _, entry in pairs] if row[1] == "array" else dict(pairs)
    return item


def beneath(paths: set[str], path: str) -> set[str]:
    """The paths at or under the encoded path."""
    return {changed for changed in paths if changed == path or changed.startswith(path[:-1] + ",")}


def refreshed(connection: Connection, slug: str, state: dict, paths: set, ahead: Ahead) -> dict | None:
    """The ledger state as stored now, given the changed paths and the rows read ahead for them; None when the state
    lacks a container the store holds."""
    try:
        return dict(build(connection, slug, ROOT, state, touched(paths), paths, ahead))
    except KeyError:
        return None


def stored_rows(connection: Connection, slug: str, paths: set[str]) -> dict[str, tuple[Any, ...]]:
    """The position, kind and value stored at each of paths that is stored, read in one query per CHUNK paths."""
    found = batched(connection, slug, "path, position, kind, value", "path", paths)
    return {path: (position, kind, value) for path, position, kind, value in found}


def batched(connection: Connection, slug: str, columns: str, column: str, wanted: set[str]) -> Iterator[Any]:
    """The columns of every row whose column holds one of wanted, read in one query per CHUNK values."""
    listed = list(wanted)
    for start in range(0, len(listed), CHUNK):
        chunk = listed[start : start + CHUNK]
        marks = ",".join("?" * len(chunk))
        query = " UNION ALL ".join(
            f"SELECT {columns} FROM {table} WHERE slug=? AND {column} IN ({marks})" for table in TABLES
        )
        yield from connection.execute(query, [value for _ in TABLES for value in (slug, *chunk)])


def read_ahead(connection: Connection, slug: str, paths: set[str]) -> Ahead:
    """The rows a refresh over the changed paths reads, in one query for the paths they touch and one for the child
    rows, each per CHUNK values."""
    looked: set[str] = touched(paths)
    stored = stored_rows(connection, slug, looked)
    kinds: dict[str, str] = {path: row[1] for path, row in stored.items()}
    reread: set[str] = {ROOT}
    for path in paths:
        above = encode(json.loads(path)[:-1])
        if kinds.get(path, "value") != "value":
            reread.add(path)
        elif kinds.get(above) == "array" or (path not in kinds and kinds.get(above) == "object"):
            reread.add(above)
    return Ahead(looked, stored, rows_below(connection, slug, reread))


def below(connection: Connection, slug: str, path: str, ahead: Ahead | None) -> list[tuple[Any, ...]]:
    """The child rows of path, kept with the rows read ahead when they lacked it."""
    if ahead is None:
        return child_rows(connection, slug, path)
    if path not in ahead.below:
        ahead.below[path] = child_rows(connection, slug, path)
    return ahead.below[path]


def looked_up(connection: Connection, slug: str, paths: set[str], ahead: Ahead | None) -> dict[str, tuple[Any, ...]]:
    """The stored rows of paths, from the rows read ahead when those cover them all."""
    if ahead is None or not paths <= ahead.looked:
        return stored_rows(connection, slug, paths)
    return {path: ahead.stored[path] for path in paths if path in ahead.stored}


def reached(
    connection: Connection, slug: str, path: str, old: list[Any], paths: set[str], ahead: Ahead | None = None
) -> list[tuple[int, str]] | None:
    """The position and path of each child of the array at path that paths reached, children added at its end last;
    None when the array itself changed or a child was removed, moved or added anywhere else."""
    if path in paths:
        return None
    depth = len(json.loads(path))
    wanted = {encode(json.loads(changed)[: depth + 1]) for changed in paths}
    stored = looked_up(connection, slug, wanted, ahead)
    if any(child not in stored or stored[child][1] != "object" for child in wanted):
        return None
    found = sorted((int(stored[child][0]), child) for child in wanted)
    kept = [pair for pair in found if pair[0] < len(old)]
    if not all(same_child(old, position, json.loads(child)[-1]) for position, child in kept):
        return None
    added = found[len(kept) :]
    names = [json.loads(child)[-1] for _, child in added]
    if [position for position, _ in added] != list(range(len(old), len(old) + len(added))):
        return None
    if not all(name[0] == "id" and name[2] == 0 for name in names):
        return None
    ids = [name[1] for name in names]
    if ids and any(isinstance(item, dict) and cast(dict[str, Any], item).get("id") in ids for item in old):
        return None
    return found


def rebuilt(connection: Connection, slug: str, path: str, old: list, paths: set) -> list | None:
    """The array at path as stored now, rebuilding only the children paths reached; None as ``reached`` gives it."""
    found = reached(connection, slug, path, old, paths)
    if found is None:
        return None
    dirty, items = touched(paths), list(old)
    for position, child in found:
        held = old[position] if position < len(old) else None
        items[position : position + 1] = [dict(build(connection, slug, child, held, dirty))]
    return items


def relisted(
    connection: Connection, slug: str, path: str, old: list[Any], paths: set[str], ahead: Ahead | None = None
) -> list[Any] | None:
    """The array at path as stored now, rereading only the keys paths reach in each child they reached; None as
    ``reached`` gives it."""
    found = reached(connection, slug, path, old, paths, ahead)
    if found is None:
        return None
    dirty, items = touched(paths), list(old)
    for position, child in found:
        held: Any = old[position] if position < len(old) else None
        item = None if held is None else patched(connection, slug, child, held, beneath(paths, child), ahead)
        if item is None:
            item = dict(build(connection, slug, child, held, dirty, paths, ahead))
        items[position : position + 1] = [item]
    return items


def same_child(old: list, position: int, identity: list) -> bool:
    """Whether the child stored at position is the first old child with the id identity names."""
    if identity[0] != "id" or identity[2] != 0 or position >= len(old):
        return False
    item = old[position]
    return isinstance(item, dict) and item.get("id") == identity[1]
