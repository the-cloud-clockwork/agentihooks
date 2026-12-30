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
WITH member_paths AS (SELECT path FROM fields WHERE slug=? AND parent=?),
claim_paths AS (
    SELECT path FROM fields WHERE slug=? AND parent IN (SELECT path FROM member_paths) AND key=?
)
SELECT path, parent, key, position, kind, value FROM fields
WHERE slug=? AND (
    parent=? OR (parent IN (SELECT path FROM member_paths) AND key=?)
    OR path IN (SELECT path FROM claim_paths) OR parent IN (SELECT path FROM claim_paths)
)
"""


def snapshot(connection: Any, slug: str, name: str) -> tuple[dict[str, tuple[Any, ...]], list[str]] | None:
    rows = partial_rows(connection, slug, (["_meta", "members", name], ["policy"]))
    state = _REPOSITORY.assembled(slug, rows, None)
    member = state.get("_meta", {}).get("members", {}).get(name)
    if member is None:
        return None
    for path, parent, key, position, kind, value in connection.execute(
        OWNERS, (slug, MEMBERS, slug, encode("claims"), slug, MEMBERS, encode("role"))
    ):
        rows[path] = ("fields", parent, key, position, kind, value)
    events = [value for (value,) in connection.execute(READ_SINCE, (slug, member.get("handled_rev", 0)))]
    return rows, events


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
    rows, values = found
    state = _REPOSITORY.assembled(slug, rows, None)
    state["_meta"]["events"] = [event for value in values if (event := json.loads(value)).get("by") == "operator"]
    return state
