import json
from sqlite3 import Connection
from typing import Any, cast

from .rows import TABLES, children, encode

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS row_changes (slug TEXT, generation INTEGER, paths TEXT, PRIMARY KEY(slug,generation));\n"
    + "".join(f"CREATE INDEX IF NOT EXISTS {table}_parent ON {table}(slug,parent);\n" for table in TABLES)
)
RECORD = "INSERT INTO row_changes VALUES (?, ?, ?)"
PRUNE = "DELETE FROM row_changes WHERE slug=? AND generation<=?"
CHANGES = (
    "SELECT generation, paths FROM row_changes WHERE slug=? AND generation>? AND generation<=? ORDER BY generation"
)
ROOT = "[]"
PATHS_KEPT = 5000
CHUNK = 5000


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


def touched(paths: set) -> set:
    above = set(paths)
    for path in paths:
        parts = json.loads(path)
        above.update(encode(parts[:depth]) for depth in range(len(parts)))
    return above


def child_rows(connection: Connection, slug: str, parent: str) -> list:
    rows = []
    for table in TABLES:
        rows.extend(
            connection.execute(
                f"SELECT path, key, position, kind, value FROM {table} WHERE slug=? AND parent=?", (slug, parent)
            )
        )
    return sorted(rows, key=lambda row: row[2])


def build(
    connection: Connection, slug: str, path: str, old: Any, dirty: set[str], changed: set[str] | None = None
) -> list[tuple[Any, Any]]:
    """The children of the container at path as stored now, reusing each child of its old value that no change
    reached; given the changed paths, an object child rereads only the keys they reach."""
    known: dict[str, Any] = {encode(parts): child for child, parts, *_ in children(old, json.loads(path), None)}
    items: list[tuple[Any, Any]] = []
    rows: list[tuple[Any, ...]] = child_rows(connection, slug, path)
    for child, key, _, child_kind, value in rows:
        item: Any = None
        if child_kind == "value":
            item = json.loads(value)
        elif child in dirty:
            held = known.get(child)
            if changed is not None:
                item = reused(connection, slug, child, child_kind, held, beneath(changed, child))
            if item is None:
                pairs = build(connection, slug, child, held, dirty, changed)
                item = [entry for _, entry in pairs] if child_kind == "array" else dict(pairs)
        else:
            item = known[child]
        items.append((json.loads(key), item))
    return items


def reused(connection: Connection, slug: str, path: str, kind: str, old: Any, paths: set[str]) -> Any:
    """The container at path as stored now, rereading only the children paths reach; None when the caller must reread
    every child."""
    if kind == "object" and isinstance(old, dict):
        return patched(connection, slug, path, cast(dict[str, Any], old), paths)
    if kind == "array" and isinstance(old, list):
        return relisted(connection, slug, path, cast(list[Any], old), paths)
    return None


def patched(
    connection: Connection, slug: str, path: str, old: dict[str, Any], paths: set[str]
) -> dict[str, Any] | None:
    """The object at path as stored now, rereading only the keys paths reach in their stored order; None when the
    object itself changed, a reached key is gone or a new key is stored anywhere but last, so the caller rereads
    every key."""
    if path in paths:
        return None
    depth, dirty, item = len(json.loads(path)), touched(paths), dict(old)
    wanted = {encode(json.loads(changed)[: depth + 1]) for changed in paths}
    stored = stored_rows(connection, slug, wanted)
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
        nested = reused(connection, slug, child, row[1], held, under)
        if row[1] == "value":
            item[key] = json.loads(row[2])
        elif nested is not None:
            item[key] = nested
        else:
            pairs = build(connection, slug, child, held, dirty, paths)
            item[key] = [entry for _, entry in pairs] if row[1] == "array" else dict(pairs)
    return item


def beneath(paths: set[str], path: str) -> set[str]:
    """The paths at or under the encoded path."""
    return {changed for changed in paths if changed == path or changed.startswith(path[:-1] + ",")}


def refreshed(connection: Connection, slug: str, state: dict, paths: set) -> dict | None:
    try:
        return dict(build(connection, slug, ROOT, state, touched(paths), paths))
    except KeyError:
        return None


def stored_rows(connection: Connection, slug: str, paths: set[str]) -> dict[str, tuple]:
    """The position, kind and value stored at each of paths that is stored, read in one query per CHUNK paths."""
    listed = list(paths)
    found: dict[str, tuple] = {}
    for start in range(0, len(listed), CHUNK):
        chunk = listed[start : start + CHUNK]
        marks = ",".join("?" * len(chunk))
        query = " UNION ALL ".join(
            f"SELECT path, position, kind, value FROM {table} WHERE slug=? AND path IN ({marks})" for table in TABLES
        )
        rows = connection.execute(query, [value for _ in TABLES for value in (slug, *chunk)])
        found.update((path, (position, kind, value)) for path, position, kind, value in rows)
    return found


def reached(
    connection: Connection, slug: str, path: str, old: list[Any], paths: set[str]
) -> list[tuple[int, str]] | None:
    """The position and path of each child of the array at path that paths reached, children added at its end last;
    None when the array itself changed or a child was removed, moved or added anywhere else."""
    if path in paths:
        return None
    depth = len(json.loads(path))
    wanted = {encode(json.loads(changed)[: depth + 1]) for changed in paths}
    stored = stored_rows(connection, slug, wanted)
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


def relisted(connection: Connection, slug: str, path: str, old: list[Any], paths: set[str]) -> list[Any] | None:
    """The array at path as stored now, rereading only the keys paths reach in each child they reached; None as
    ``reached`` gives it."""
    found = reached(connection, slug, path, old, paths)
    if found is None:
        return None
    dirty, items = touched(paths), list(old)
    for position, child in found:
        held: Any = old[position] if position < len(old) else None
        item = None if held is None else patched(connection, slug, child, held, beneath(paths, child))
        if item is None:
            item = dict(build(connection, slug, child, held, dirty, paths))
        items[position : position + 1] = [item]
    return items


def same_child(old: list, position: int, identity: list) -> bool:
    """Whether the child stored at position is the first old child with the id identity names."""
    if identity[0] != "id" or identity[2] != 0 or position >= len(old):
        return False
    item = old[position]
    return isinstance(item, dict) and item.get("id") == identity[1]
