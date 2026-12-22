"""The life of a ledger: HOME, archive, trash, deletion."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

HOUR_MS = 60 * 60 * 1000
DAY_MS = 24 * HOUR_MS
HOME_HOURS = 8
PAUSED_DAYS = 30
ARCHIVE_DAYS = 7
TRASH_DAYS = 30
HOME, ARCHIVE, TRASH, DELETED = "home", "archive", "trash", "deleted"
FIRST_ACTIVE = ("rig-grade-swarm",)
RESTING = ("paused", "stopping", "stopped")
UNCHECKED = f"{HOME_HOURS} hours without the active check"
PAUSED = f"paused for {PAUSED_DAYS} days"
KEPT = f"{ARCHIVE_DAYS} days in the archive without the active check"
EXPIRED = f"{TRASH_DAYS} days in the trash"


@dataclass(frozen=True)
class Marks:
    trash: Mapping[str, int]
    archive: Mapping[str, int]
    active: Mapping[str, int]
    paused: Mapping[str, int]
    fresh: Mapping[str, int]
    began: int | None

    def where(self, slug: str) -> str:
        return TRASH if slug in self.trash else ARCHIVE if slug in self.archive else HOME


@dataclass(frozen=True)
class Move:
    slug: str
    source: str
    target: str
    why: str


def leaves_home(row: Mapping[str, Any], marks: Marks, state: str | None) -> int | None:
    if marks.began is None:
        return None
    slug = row["slug"]
    since: int = max(marks.began, marks.fresh.get(slug, 0), row["created_at"] or 0, row["arrived_at"])
    if slug not in marks.active:
        return since + HOME_HOURS * HOUR_MS
    if state is None:
        return max(since, row["updated_at"] or 0) + PAUSED_DAYS * DAY_MS
    paused = marks.paused.get(slug)
    return None if paused is None else paused + PAUSED_DAYS * DAY_MS


def leaves_archive(row: Mapping[str, Any], marks: Marks) -> int | None:
    slug = row["slug"]
    if slug in marks.active:
        return None
    since: int = max(marks.archive[slug], marks.fresh.get(slug, 0), row["arrived_at"])
    return since + ARCHIVE_DAYS * DAY_MS


def on_home(row: Mapping[str, Any], marks: Marks, state: str | None) -> dict[str, Any]:
    slug = row["slug"]
    return {
        "active": slug in marks.active,
        "leaves_at": leaves_home(row, marks, state),
        "paused_at": marks.paused.get(slug),
    }


def in_archive(row: Mapping[str, Any], marks: Marks) -> dict[str, Any]:
    slug = row["slug"]
    return {
        "active": slug in marks.active,
        "archived_at": marks.archive[slug],
        "leaves_at": leaves_archive(row, marks),
    }


def of(row: Mapping[str, Any], marks: Marks, state: str | None) -> dict[str, Any]:
    slug = row["slug"]
    where = marks.where(slug)
    found = {"where": where, "created_at": row["created_at"], "archived_at": None, "paused_at": None}
    if where == HOME:
        return {**found, **on_home(row, marks, state)}
    if where == ARCHIVE:
        return {**found, **in_archive(row, marks)}
    return {**found, "active": slug in marks.active, "leaves_at": marks.trash[slug] + TRASH_DAYS * DAY_MS}


def rests(row: Mapping[str, Any], state: str) -> bool:
    return state in RESTING or row["closed_at"] is not None


def paused_since(
    rows: Iterable[Mapping[str, Any]], marks: Marks, states: Mapping[str, str | None], now: int
) -> dict[str, int]:
    found: dict[str, int] = {}
    for row in rows:
        slug = row["slug"]
        state = states.get(slug)
        if state is not None and rests(row, state):
            found[slug] = marks.paused.get(slug, now)
        elif slug not in states and slug in marks.paused:
            found[slug] = marks.paused[slug]
    return found


def due(rows: Iterable[Mapping[str, Any]], marks: Marks, states: Mapping[str, str | None], now: int) -> list[Move]:
    found: list[Move] = []
    for row in rows:
        slug = row["slug"]
        where = marks.where(slug)
        if where == HOME and slug in states:
            move = Move(slug, HOME, ARCHIVE, PAUSED if slug in marks.active else UNCHECKED)
            at = leaves_home(row, marks, states[slug])
        elif where == ARCHIVE:
            move, at = Move(slug, ARCHIVE, TRASH, KEPT), leaves_archive(row, marks)
        else:
            continue
        if at is not None and at <= now:
            found.append(move)
    return found


def expired(trash: Mapping[str, Any], now: int) -> list[str]:
    return sorted(slug for slug, at in trash.items() if isinstance(at, int) and now - at > TRASH_DAYS * DAY_MS)
