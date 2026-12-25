import hashlib
import json
import sqlite3

from .rows import changes, encode

LAST = "SELECT MAX(position) FROM events WHERE slug=?"
READ = "SELECT value FROM events WHERE slug=? ORDER BY position"
READ_SINCE = "SELECT value FROM events WHERE slug=? AND revision>? ORDER BY position"
COUNT = "SELECT COUNT(*) FROM events WHERE slug=?"
APPEND = "INSERT INTO events VALUES (?, ?, ?, ?, ?)"
TRIM = (
    "DELETE FROM events WHERE slug=? AND position NOT IN "
    "(SELECT position FROM events WHERE slug=? ORDER BY position DESC LIMIT ?)"
)


def read_events(
    connection: sqlite3.Connection, slug: str, held: list[dict[str, object]] | None = None
) -> list[dict[str, object]]:
    """The stored event log; given the log an earlier generation held, only the events after its newest revision are
    read and the rest are its own, since a write only appends events and drops the oldest."""
    newest = held[-1].get("rev") if held else None
    if held and isinstance(newest, int):
        added: list[dict[str, object]] = [
            json.loads(value) for (value,) in connection.execute(READ_SINCE, (slug, newest))
        ]
        (stored,) = connection.execute(COUNT, (slug,)).fetchone()
        dropped = len(held) + len(added) - stored
        if 0 <= dropped <= len(held):
            return [*held[dropped:], *added]
    return [json.loads(value) for (value,) in connection.execute(READ, (slug,))]


def write_events(connection, slug: str, events: list) -> None:
    desired = {}
    occurrences = {}
    for position, event in enumerate(events):
        if "rev" not in event:
            raise ValueError("ledger event must have a revision")
        value = encode(event)
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
        occurrence = occurrences.get(digest, 0)
        occurrences[digest] = occurrence + 1
        desired[f"{digest}:{occurrence}"] = (event.get("rev"), position, value)
    old = {
        key: (revision, position, value)
        for key, revision, position, value in connection.execute(
            "SELECT key,revision,position,value FROM events WHERE slug=?", (slug,)
        )
    }
    for key, row in changes(old, desired).items():
        if row is None:
            connection.execute("DELETE FROM events WHERE slug=? AND key=?", (slug, key))
        elif key in old and old[key][2] == row[2]:
            connection.execute("UPDATE events SET position=? WHERE slug=? AND key=?", (row[1], slug, key))
        else:
            connection.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                (slug, key, *row),
            )


def append_events(connection, slug: str, events: list, kept: int) -> None:
    """Add a mutation's events after the newest one and drop the oldest past `kept`; older rows stay untouched."""
    if not events:
        return
    (last,) = connection.execute(LAST, (slug,)).fetchone()
    start = -1 if last is None else last
    for offset, event in enumerate(events, 1):
        if "rev" not in event:
            raise ValueError("ledger event must have a revision")
        connection.execute(APPEND, (slug, f"p{start + offset}", event.get("rev"), start + offset, encode(event)))
    connection.execute(TRIM, (slug, slug, kept))


def trim_events(connection, slug: str, kept: int) -> None:
    connection.execute(TRIM, (slug, slug, kept))


def retained(events: list, ack: int | None, kept: int, ceiling: int, horizon: int | None = None) -> int:
    """Index of the oldest event to keep: the newest `kept`, every one after `ack` or newer than `horizon`,
    never more than `ceiling`."""
    start = max(0, len(events) - kept)
    if ack is not None:
        start = min(start, next((index for index, event in enumerate(events) if event.get("rev", 0) > ack), start))
    if horizon is not None:
        start = next((index for index, event in enumerate(events[:start]) if event.get("at", 0) > horizon), start)
    return max(start, len(events) - ceiling)


def keep_events(meta: dict, events: list, core, at: int) -> None:
    """Append events to the meta log, trim it by `retained` and mark the highest revision trimmed."""
    log = meta["events"] + events
    start = retained(log, meta.get("events_ack"), core.EVENTS_KEPT, core.EVENTS_CEILING, at - core.EVENTS_WINDOW_MS)
    if start:
        meta["events_trimmed"] = log[start - 1].get("rev", 0)
    meta["events"] = log[start:]
