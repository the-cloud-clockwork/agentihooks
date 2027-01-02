import json
from collections.abc import Iterator
from typing import Any, cast

from scripts.swarm_ledger import models

FIELDS, RESOURCES, THREADS = TABLES = ("fields", "resources", "threads")
COLLECTIONS = models.RECORD_COLLECTIONS
THREAD_NAMES = models.THREAD_NAMES


ENCODER = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def encode(value: object) -> str:
    return ENCODER.encode(value)


CHANGED_LIMIT = 64


def _identity(child: object, index: int) -> list[object]:
    if isinstance(child, dict) and "id" in child:
        return ["id", cast("dict[str, object]", child)["id"]]
    return ["index", index]


def _token(identity: list[object]) -> tuple[object, ...] | str:
    return tuple(identity) if identity[0] == "index" or type(identity[1]) is str else encode(identity)


def _occurrence(right: list[object], index: int, identity: list[object]) -> int:
    if identity[0] == "index":
        return 0
    token = _token(identity)
    return sum(1 for position in range(index) if _token(_identity(right[position], position)) == token)


def _changed_children(
    left: list[object], right: list[object], parts: list[object]
) -> list[tuple[object, object, list[object], int]] | None:
    """Return bounded edits and appends with stable prefix identities, or None for a full comparison."""
    appended = len(right) - len(left)
    if not 0 <= appended <= CHANGED_LIMIT:
        return None
    changed: list[tuple[object, object, list[object], int]] = []
    for index, (old, new) in enumerate(zip(left, right)):
        if old is new:
            continue
        identity = _identity(new, index)
        if len(changed) + appended == CHANGED_LIMIT or _token(_identity(old, index)) != _token(identity):
            return None
        changed.append((old, new, [*parts, [*identity, _occurrence(right, index, identity)]], index))
    for index in range(len(left), len(right)):
        identity = _identity(right[index], index)
        changed.append((None, right[index], [*parts, [*identity, _occurrence(right, index, identity)]], index))
    return changed


def children(item: object, parts: list[object], table: str) -> Iterator[tuple[object, list[object], object, int, str]]:
    """(child, parts, key, position, table) of a container, in the path scheme flatten stores."""
    if isinstance(item, dict):
        for index, (name, child) in enumerate(item.items()):
            bucket = THREADS if name in THREAD_NAMES else table
            if not parts and name in COLLECTIONS:
                bucket = RESOURCES
            yield child, [*parts, name], name, index, bucket
    elif isinstance(item, list):
        seen = {}
        for index, child in enumerate(item):
            identity = _identity(child, index)
            token = _token(identity)
            occurrence = seen.get(token, 0)
            seen[token] = occurrence + 1
            yield child, [*parts, [*identity, occurrence]], index, index, table


def visit(rows, item, parts, parent, key, position, table):
    path = encode(parts)
    kind = "object" if isinstance(item, dict) else "array" if isinstance(item, list) else "value"
    rows[path] = (table, parent, encode(key), position, kind, encode(item) if kind == "value" else "null")
    for child, child_parts, name, index, bucket in children(item, parts, table):
        visit(rows, child, child_parts, path, name, index, bucket)


def flatten(value: object) -> dict:
    rows = {}
    visit(rows, value, [], None, None, 0, "fields")
    return rows


def _list_paths(children):
    paths = [child[1][-1] for child in children]
    return paths if all(path[0] == "index" or type(path[1]) is str for path in paths) else None


def _dict_paths_match(left, right):
    return (
        all(type(key) is str for key in left)
        and all(type(key) is str for key in right)
        and list(left) == list(right)[: len(left)]
    )


def _child_paths_match(left, right, old_children, new_children):
    if type(left) is list:
        old_paths, new_paths = _list_paths(old_children), _list_paths(new_children)
        if old_paths is not None and new_paths is not None:
            return old_paths == new_paths[: len(old_paths)]
    names = [encode(child[1]) for child in old_children]
    return names == [encode(child[1]) for child in new_children[: len(names)]]


def _walk_dictionary(left, right, parts, table, walk, after):
    encoded_parent = encode(parts)
    for index, (name, child) in enumerate(right.items()):
        if index < len(left) and left[name] is child and type(child) is not float:
            continue
        bucket = THREADS if name in THREAD_NAMES else table
        if not parts and name in COLLECTIONS:
            bucket = RESOURCES
        child_parts = [*parts, name]
        if index < len(left):
            walk(left[name], child, child_parts, encoded_parent, name, index, bucket)
        else:
            visit(after, child, child_parts, encoded_parent, name, index, bucket)


def diff(old: object, new: object) -> tuple[dict, dict]:
    """The stored rows of `old` and `new` under every path that differs, descending only into changed values."""
    before, after = {}, {}

    def walk(
        left: object, right: object, parts: list[object], parent: str | None, key: object, position: int, table: str
    ) -> None:
        if type(left) is type(right) and left == right:
            return
        same_shape = type(left) is type(right) and isinstance(left, (dict, list))
        if same_shape:
            changed = (
                _changed_children(cast("list[object]", left), cast("list[object]", right), parts)
                if type(left) is list
                else None
            )
            if changed is not None:
                encoded_parent = encode(parts)
                for old_child, new_child, child_parts, index in changed:
                    if index < len(cast("list[object]", left)):
                        walk(old_child, new_child, child_parts, encoded_parent, index, index, table)
                    else:
                        visit(after, new_child, child_parts, encoded_parent, index, index, table)
                return
            if type(left) is dict and _dict_paths_match(left, right):
                _walk_dictionary(left, right, parts, table, walk, after)
                return
            old_children = list(children(left, parts, table))
            new_children = list(children(right, parts, table))
            if _child_paths_match(left, right, old_children, new_children):
                encoded_parent = encode(parts)
                for (old_child, child_parts, name, index, bucket), new_child in zip(old_children, new_children):
                    walk(old_child, new_child[0], child_parts, encoded_parent, name, index, bucket)
                for child, child_parts, name, index, bucket in new_children[len(old_children) :]:
                    visit(after, child, child_parts, encoded_parent, name, index, bucket)
                return
        visit(before, left, parts, parent, key, position, table)
        visit(after, right, parts, parent, key, position, table)

    walk(old, new, [], None, None, 0, "fields")
    return before, after


def assemble(rows: dict, built: dict[str, Any] | None = None) -> object:
    """The value stored in rows; each path in built gives its container as is, without assembling the rows below it."""
    ready = built or {}
    children = {}
    for path, row in rows.items():
        children.setdefault(row[1], []).append((path, row))

    def build(path: str) -> Any:
        if path in ready:
            return ready[path]
        row = rows[path]
        if row[4] == "value":
            return json.loads(row[5])
        ordered = sorted(children.get(path, []), key=lambda child: child[1][3])
        if row[4] == "array":
            return [build(key) for key, _ in ordered]
        return {json.loads(child[2]): build(key) for key, child in ordered}

    try:
        return build("[]")
    finally:
        build = None


def read_rows(connection, slug: str) -> dict:
    rows = {}
    for table in TABLES:
        for path, parent, key, position, kind, value in connection.execute(
            f"SELECT path, parent, key, position, kind, value FROM {table} WHERE slug=?", (slug,)
        ):
            rows[path] = (table, parent, key, position, kind, value)
    return rows


Placements = tuple[dict[str, Any], dict[str, list[tuple[int, str, Any]]]]


def load(connection: Any, slug: str) -> Placements:
    """Every stored container by path and the parsed children of each, read without first collecting every stored row
    and its raw value text; ``placed`` builds the document from them once the read transaction ended."""
    read = getattr(connection, "stream", connection.execute)
    containers: dict[str, Any] = {}
    for table in TABLES:
        for path, kind in read(f"SELECT path, kind FROM {table} WHERE slug=? AND kind<>'value'", (slug,)):
            containers[path] = [] if kind == "array" else {}
    children: dict[str, list[tuple[int, str, Any]]] = {}
    for table in TABLES:
        for path, parent, key, position, kind, value in read(
            f"SELECT path, parent, key, position, kind, value FROM {table} WHERE slug=?", (slug,)
        ):
            child = json.loads(value) if kind == "value" else containers[path]
            children.setdefault(parent, []).append((position, key, child))
    return containers, children


def placed(found: Placements) -> dict[str, Any]:
    """The document assemble(read_rows(connection, slug)) gives, built in place from what ``load`` read."""
    containers, children = found
    for parent, items in children.items():
        container = containers.get(parent)
        items.sort(key=lambda item: item[0])
        if type(container) is list:
            container.extend(child for _, _, child in items)
        elif container is not None:
            container.update((json.loads(key), child) for _, key, child in items)
    return containers["[]"]


def changes(before: dict, after: dict) -> dict:
    missing = object()
    return {
        key: after.get(key)
        for key in before.keys() | after.keys()
        if before.get(key, missing) != after.get(key, missing)
    }


def write_rows(connection, slug: str, before: dict, after: dict) -> list:
    deletes, upserts = {}, {}
    changed = changes(before, after)
    for path, row in changed.items():
        old = before.get(path)
        if old and (row is None or old[0] != row[0]):
            deletes.setdefault(old[0], []).append((slug, path))
        if row is not None:
            upserts.setdefault(row[0], []).append((slug, path, *row[1:]))
    for table, rows in deletes.items():
        connection.executemany(f"DELETE FROM {table} WHERE slug=? AND path=?", rows)
    for table, rows in upserts.items():
        connection.executemany(
            f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(slug,path) DO UPDATE SET parent=excluded.parent,key=excluded.key,position=excluded.position,kind=excluded.kind,value=excluded.value",
            rows,
        )
    return list(changed)
