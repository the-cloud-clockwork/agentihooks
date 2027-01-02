"""The hold of a task's pull request for the word of one seat, and the record of who released it.

``merge_hold`` names the seat, such as ``slave@rig``. A standing hold is cleared only in one write with its
``merge_release``, by that seat, a master or the operator, whose command writes as the swarm.
"""

import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, cast

FIELD = "merge_hold"
RELEASE = "merge_release"
SEAT = re.compile(r"[a-z]+(?:-\d+)?@[a-z0-9][a-z0-9-]*")
MASTER = "master"
SWARM = "swarm"
OPERATOR = "operator"
STANDS = (
    "tasks/{task} is held for the word of {seat}: only that seat, a master or the operator clears it with "
    "agentihooks swarm <slug> merge release <url>"
)


def seat(task: dict[str, Any]) -> str:
    """The seat whose word the task's pull request waits for, empty when nothing holds it."""
    return str(task.get(FIELD) or "")


def released(task: dict[str, Any], url: str) -> int:
    """When a seat's word released the pull request at ``url``, 0 while it is held or was never released."""
    release: dict[str, Any] = task.get(RELEASE) or {}
    return release["at"] if release.get("url") == url and not seat(task) else 0


def utc_ms(value: object) -> int:
    if not isinstance(value, str):
        raise ValueError("merge_release window must use UTC timestamps")
    try:
        at = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("merge_release window must use UTC timestamps") from exc
    if at.utcoffset() != timedelta(0):
        raise ValueError("merge_release window must use UTC timestamps with Z or +00:00")
    return int(at.timestamp() * 1000)


def window(earliest: str | None, latest: str | None) -> dict[str, str]:
    if earliest is None and latest is None:
        return {}
    if earliest is None or latest is None:
        raise ValueError("merge_release window needs both earliest and latest UTC timestamps")
    if utc_ms(earliest) > utc_ms(latest):
        raise ValueError("merge_release earliest must be no later than latest")
    return {"earliest": earliest, "latest": latest}


def window_refusal(task: dict[str, Any], url: str, now: int) -> str:
    release: dict[str, Any] = task.get(RELEASE) or {}
    if release.get("url") != url or "earliest" not in release:
        return ""
    earliest, latest = release["earliest"], release["latest"]
    if utc_ms(earliest) <= now <= utc_ms(latest):
        return ""
    return f"{url} is held for the UTC window {earliest} to {latest}"


def check(fields: dict[str, Any]) -> None:
    """Refuse a malformed hold or release in an op's fields."""
    held = fields.get(FIELD, "")
    if not isinstance(held, str) or (held and not SEAT.fullmatch(held)):
        raise ValueError(f"{FIELD} must name one seat, such as slave@rig, or be empty")
    if RELEASE in fields and not _named(fields[RELEASE]):
        raise ValueError(f"{RELEASE} must be an object with the seat, by, at and url of the release")


def _named(release: Any) -> bool:
    if not isinstance(release, dict):
        return False
    found = cast(dict[str, Any], release)
    texts = [found.get(key) for key in ("seat", "by", "url")]
    if not all(isinstance(text, str) and text for text in texts) or type(found.get("at")) is not int:
        return False
    try:
        bounds = window(found.get("earliest"), found.get("latest"))
    except ValueError:
        return False
    return set(found) == {"seat", "by", "at", "url"} | bounds.keys()


def write_refusal(
    task: dict[str, Any],
    fields: dict[str, Any],
    by: str,
    lane_of: Callable[[str], str],
    seat_of: Callable[[str, str], str],
) -> str:
    """Why a write that clears or moves a standing hold, or records a release, is refused, empty when it may land.
    ``seat_of`` reads the seat an agent of a swarm sits in, and is asked only about a release by a writer that is no
    master."""
    held = seat(task)
    touched = (FIELD in fields and fields[FIELD] != held) or RELEASE in fields
    if not held or not touched or _clears(held, fields, by, lane_of, seat_of):
        return ""
    return STANDS.format(task=task.get("id"), seat=held)


def _clears(
    held: str, fields: dict[str, Any], by: str, lane_of: Callable[[str], str], seat_of: Callable[[str, str], str]
) -> bool:
    release: dict[str, Any] = fields.get(RELEASE) or {}
    if fields.get(FIELD) != "" or release.get("seat") != held:
        return False
    if by == SWARM:
        return release["by"] == OPERATOR
    return release["by"] == by and (lane_of(by) == MASTER or seat_of(held.partition("@")[2], by) == held)
