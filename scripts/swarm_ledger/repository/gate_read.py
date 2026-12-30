import json
import sqlite3
from typing import Any, cast

from . import sqlite
from .events import READ_SINCE
from .rows import encode
from .sqlite import BEGIN, Missing, partial_rows

_REPOSITORY = cast(Any, sqlite)

MEMBERS = encode(["_meta", "members"])
OWNERS = """
SELECT m.key, r.kind, r.value, c.kind, c.value, v.position, v.kind, v.value
FROM fields m
LEFT JOIN fields r ON r.slug=m.slug AND r.path=substr(m.path, 1, length(m.path)-1) || ?
LEFT JOIN fields c ON c.slug=m.slug AND c.path=substr(m.path, 1, length(m.path)-1) || ?
LEFT JOIN fields v ON v.slug=m.slug AND v.parent=c.path
WHERE m.slug=? AND m.parent=? ORDER BY m.position, v.position
"""


def ownership(connection: Any, slug: str) -> dict[str, dict[str, Any]]:
    found = dict[str, dict[str, Any]]()
    nested = set[str]()
    parameters = (',"role"]', ',"claims"]', slug, MEMBERS)
    for key, role_kind, role, kind, value, _position, child_kind, child_value in connection.execute(OWNERS, parameters):
        name = json.loads(key)
        if name not in found:
            member = dict[str, Any]()
            if role_kind == "value":
                member["role"] = json.loads(role)
            elif role_kind is not None:
                nested.add(name)
            if kind == "array":
                member["claims"] = []
            elif kind == "value":
                member["claims"] = json.loads(value)
            elif kind is not None:
                nested.add(name)
            found[name] = member
        if kind == "array" and child_kind == "value":
            found[name]["claims"].append(json.loads(child_value))
        elif child_kind is not None:
            nested.add(name)
    for name in nested:
        parts = (["_meta", "members", name, "role"], ["_meta", "members", name, "claims"])
        state = _REPOSITORY.assembled(slug, partial_rows(connection, slug, parts), None)
        found[name] = state["_meta"]["members"][name]
    return found


def snapshot(connection: Any, slug: str, name: str) -> tuple[dict[str, Any], list[str]] | None:
    rows = partial_rows(connection, slug, (["_meta", "members", name], ["policy"]))
    state = _REPOSITORY.assembled(slug, rows, None)
    member = state.get("_meta", {}).get("members", {}).get(name)
    if member is None:
        return None
    members = ownership(connection, slug)
    members[name] = member
    state["_meta"]["members"] = members
    events = [value for (value,) in connection.execute(READ_SINCE, (slug, member.get("handled_rev", 0)))]
    return state, events


def read_gate(directory: object, slug: str, name: str) -> dict[str, Any] | None:
    with _REPOSITORY.read_only(directory) as connection:
        if connection is None:
            return None
        try:
            with connection:
                connection.execute(BEGIN)
                found = snapshot(connection, slug, name)
        except (sqlite3.OperationalError, Missing):
            return None
    if found is None:
        return None
    state, values = found
    state["_meta"]["events"] = [event for value in values if (event := json.loads(value)).get("by") == "operator"]
    return state
