"""Meta stamp retention for closed ledger items."""

from typing import Any, cast

RETAINED_MS = 7 * 86_400_000
EVERY_MS = 86_400_000
PAUSE_MS = 600_000
CAP = 20_000
KEPT = ("rank", "group_members")
COLLECTIONS = ("tasks", "followups", "phases", "questions")
PRUNE_AT = "stamps_prune_at"


def closed(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    row = cast(dict[str, Any], item)
    return bool(row.get("done") or row.get("out_of_scope")) or row.get("state") == "done"


def expired(doc: dict[str, Any], stamps: dict[str, Any], at: int) -> list[str]:
    shut: set[tuple[str, str]] = set()
    for name in COLLECTIONS:
        rows: list[Any] = doc.get(name) or []
        shut.update((name, str(row.get("id"))) for row in rows if closed(row))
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
    if not stamps or at < int(meta.get(PRUNE_AT) or 0):
        return
    paths = expired(doc, stamps, at)
    for path in paths[-CAP:]:
        del stamps[path]
    meta[PRUNE_AT] = at + (EVERY_MS if len(paths) <= CAP else PAUSE_MS)
