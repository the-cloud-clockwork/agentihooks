"""Meta stamp retention for closed ledger items."""

from collections.abc import Collection
from typing import Any, TypeGuard

RETAINED_MS = 7 * 86_400_000
EVERY_REVISIONS = 1000
CAP = 800
KEPT = ("rank", "group_members")
COLLECTIONS = ("tasks", "followups", "phases", "questions")
DECISIONS = "master_decisions"


def is_row(item: object) -> TypeGuard[dict[str, Any]]:
    return isinstance(item, dict)


def closed(item: object) -> bool:
    return is_row(item) and (bool(item.get("done") or item.get("out_of_scope")) or item.get("state") == "done")


def expired(doc: dict[str, Any], stamps: dict[str, Any], at: int, decided: Collection[str] = ()) -> list[str]:
    shut: set[tuple[str, str]] = set()
    for name in COLLECTIONS:
        rows: list[Any] = doc.get(name) or []
        found = ((name, str(row.get("id"))) for row in rows if closed(row))
        shut.update(owner for owner in found if "/".join(owner) not in decided)
    newest: dict[tuple[str, str], int] = {}
    owned: list[tuple[tuple[str, str], str]] = []
    for path, stamp in stamps.items():
        parts = path.split("/", 2)
        if len(parts) < 3 or (parts[0], parts[1]) not in shut:
            continue
        owner = (parts[0], parts[1])
        newest[owner] = max(newest.get(owner, 0), int(stamp.get("at") or 0))
        if parts[2] not in KEPT:
            owned.append((owner, path))
    return [path for owner, path in owned if newest[owner] < at - RETAINED_MS]


def keep_stamps(doc: dict[str, Any], meta: dict[str, Any], at: int) -> None:
    stamps: dict[str, Any] | None = meta.get("stamps")
    if not stamps or meta["rev"] % EVERY_REVISIONS:
        return
    dropped = set(expired(doc, stamps, at, meta.get(DECISIONS) or {})[-CAP:])
    kept = {path: stamps[path] for path in refilled(list(stamps), dropped)}
    stamps.clear()
    stamps.update(kept)


def refilled(paths: list[str], dropped: set[str]) -> list[str]:
    """The paths without the dropped ones, each dropped path's place taken by a kept path moved from the end, so a
    prune changes the stored position of the moved paths only."""
    size = len(paths) - len(dropped)
    moved = iter([path for path in paths[size:] if path not in dropped])
    return [next(moved) if path in dropped else path for path in paths[:size]]
