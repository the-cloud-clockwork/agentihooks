import json
import sqlite3
from typing import Any, cast

from scripts.swarm_ledger import ledger_gate, ports

from . import refresh, sqlite
from .events import READ_SINCE
from .rows import encode
from .sqlite import BEGIN, PATH_END, Missing, partial_rows

_REPOSITORY = cast(Any, sqlite)
_GATE = cast(Any, ledger_gate)

MEMBERS = encode(["_meta", "members"])
BELOW_MEMBERS = MEMBERS[:-1] + ","
CREW_BUILT = "SELECT 1 FROM sqlite_master WHERE name='fields_crew'"
CLAIMING = f"SELECT path FROM fields WHERE slug=? AND path > ? AND path < ? AND {refresh.CLAIMS}"
# the role is a subquery so that no plan joins the whole table for it
LEADS = f"""
SELECT m.key FROM fields m WHERE m.slug=? AND m.{refresh.CREW}
AND (SELECT r.value FROM fields r
     WHERE r.slug=m.slug AND r.path=substr(m.path, 1, length(m.path)-1) || ',"role"]')='"orchestrator"'
ORDER BY m.position LIMIT ?
"""
FIRST_LEADS, ALL_LEADS = 50, 2**31
OWNERS = """
SELECT m.key, r.kind, r.value, c.kind, c.value, v.position, v.kind, v.value
FROM fields m
LEFT JOIN fields r ON r.slug=m.slug AND r.path=substr(m.path, 1, length(m.path)-1) || ?
LEFT JOIN fields c ON c.slug=m.slug AND c.path=substr(m.path, 1, length(m.path)-1) || ?
LEFT JOIN fields v ON v.slug=m.slug AND v.parent=c.path
WHERE m.slug=? AND {} ORDER BY m.position, v.position
"""


def lead(connection: Any, slug: str) -> str | None:
    """The orchestrator of the whole crew, read from the first members on until the one it picks is known."""
    picked: str | None = None
    for limit in (FIRST_LEADS, ALL_LEADS):
        names = [json.loads(key) for (key,) in connection.execute(LEADS, (slug, limit))]
        picked = ledger_gate.orchestrator({name: {"role": "orchestrator"} for name in names})
        if picked is None or len(names) < limit or ports.swarm().naming.lane_of(picked) == "master":
            break
    return picked


def claimants(connection: Any, slug: str, targets: set[str]) -> set[str]:
    """Who holds each targeted task by its own record."""
    if not targets:
        return set()
    paths = [encode([*_REPOSITORY.key_parts(target), "claimed_by"]) for target in sorted(targets)]
    marks = ",".join("?" * len(paths))
    query = f"SELECT value FROM resources WHERE slug=? AND path IN ({marks}) AND kind='value'"
    return {
        name for (value,) in connection.execute(query, (slug, *paths)) if isinstance(name := json.loads(value), str)
    }


def needed(connection: Any, slug: str, events: list[dict[str, Any]]) -> set[str] | None:
    """The members owner() can name or ask about for these events; None while the store has no index to find them."""
    if connection.execute(CREW_BUILT).fetchone() is None:
        return None
    mentions = [ledger_gate.mentioned(event) for event in events if ledger_gate.about_crew(event.get("target", ""))]
    targets = {target for event in events if (target := event.get("target", "")).startswith("tasks/")}
    claiming = connection.execute(CLAIMING, (slug, BELOW_MEMBERS, BELOW_MEMBERS + PATH_END))
    names = {json.loads(path)[2] for (path,) in claiming} | claimants(connection, slug, targets)
    return names | {name for name in (lead(connection, slug), *mentions) if name is not None}


def ownership(connection: Any, slug: str, names: set[str] | None = None) -> dict[str, dict[str, Any]]:
    """Role and claims of the named members in crew order, of every member without names."""
    found = dict[str, dict[str, Any]]()
    nested = set[str]()
    chosen, wanted = "m.parent=?", [MEMBERS]
    if names is not None:
        wanted = [encode(["_meta", "members", name]) for name in sorted(names)]
        # a parent condition beside the paths lets SQLite walk the crew index instead
        chosen = f"m.path IN ({','.join('?' * len(wanted))})"
    parameters = (',"role"]', ',"claims"]', slug, *wanted)
    for key, role_kind, role, kind, value, _position, child_kind, child_value in connection.execute(
        OWNERS.format(chosen), parameters
    ):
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


def snapshot(connection: Any, slug: str, name: str) -> dict[str, Any] | None:
    rows = partial_rows(connection, slug, (["_meta", "members", name], ["policy"]))
    state = _REPOSITORY.assembled(slug, rows, None)
    member = state.get("_meta", {}).get("members", {}).get(name)
    if member is None:
        return None
    stored = [json.loads(value) for (value,) in connection.execute(READ_SINCE, (slug, member.get("handled_rev", 0)))]
    state["_meta"]["events"] = [event for event in stored if event.get("by") == "operator"]
    pending = [event for _, event in _GATE.operator_events(state["_meta"])]
    if pending:
        names = needed(connection, slug, pending)
        members = ownership(connection, slug, names if names is None else names | {name})
        members[name] = member
        state["_meta"]["members"] = members
    return state


def read_gate(directory: object, slug: str, name: str) -> dict[str, Any] | None:
    with _REPOSITORY.read_only(directory) as connection:
        if connection is None:
            return None
        try:
            with connection:
                connection.execute(BEGIN)
                return snapshot(connection, slug, name)
        except (sqlite3.OperationalError, Missing):
            return None


def _named(connection: Any, slug: str, keys: tuple[str, ...], seen: dict[str, Any]) -> dict[str, Any]:
    rows: dict[str, tuple[Any, ...]] = {}
    events: list[dict[str, object]] | None = None
    for key in keys:
        if key not in seen:
            seen[key] = _REPOSITORY.fetched(connection, slug, (_REPOSITORY.key_parts(key),))
        found, history = seen[key]
        rows.update(found)
        if history is not None:
            events = history
    return cast(dict[str, Any], _REPOSITORY.assembled(slug, rows, events))


def _gate(connection: Any, slug: str, name: str, seen: dict[str, Any]) -> dict[str, Any] | None:
    state = snapshot(connection, slug, name)
    if state is None:
        return None
    flags = {
        collection: sqlite.item_fields(connection, slug, collection, ledger_gate.CLOSED_FLAGS)
        for collection in ledger_gate.CLOSING
    }
    if _GATE.closed(flags):
        return None
    targets = ledger_gate.task_targets(state["_meta"], name)
    if targets:
        collection = targets[0].partition("/")[0]
        state[collection] = _named(connection, slug, targets, seen).get(collection, [])
    return state


def read_prompt(
    directory: object, slug: str, name: str, focus: tuple[str, ...]
) -> tuple[dict[str, Any] | None, dict[str, Any] | Exception | None]:
    with _REPOSITORY.read_only(directory) as connection:
        if connection is None:
            return None, None
        try:
            with connection:
                connection.execute(sqlite.BEGIN)
                seen: dict[str, Any] = {}
                gate = _gate(connection, slug, name, seen)
                try:
                    intent: dict[str, Any] | Exception | None = _named(connection, slug, focus, seen) if focus else None
                except Exception as error:
                    intent = error
        except (sqlite3.OperationalError, sqlite.Missing):
            return None, None
    return gate, intent
