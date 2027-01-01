"""The hold of a task's pull request for the word of one seat, and the record of who released it.

``merge_hold`` names the seat, such as ``slave@rig``. A standing hold is cleared only in one write with its
``merge_release``, by that seat, a master or the operator, whose command writes as the swarm.
"""

import re
from collections.abc import Callable
from typing import Any, cast

FIELD = "merge_hold"
RELEASE = "merge_release"
SEAT = re.compile(r"(?P<lane>[a-z]+)(?:-\d+)?@[a-z0-9][a-z0-9-]*")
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


def released(task: dict[str, Any]) -> bool:
    """Whether a seat's word released the task and no new hold stands."""
    return bool(task.get(RELEASE)) and not seat(task)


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
    return len(found) == 4 and all(isinstance(text, str) and text for text in texts) and type(found.get("at")) is int


def write_refusal(task: dict[str, Any], fields: dict[str, Any], by: str, lane_of: Callable[[str], str]) -> str:
    """Why a write that clears or moves a standing hold, or records a release, is refused, empty when it may land."""
    held = seat(task)
    touched = (FIELD in fields and fields[FIELD] != held) or RELEASE in fields
    if not held or not touched or _clears(held, fields, by, lane_of):
        return ""
    return STANDS.format(task=task.get("id"), seat=held)


def _clears(held: str, fields: dict[str, Any], by: str, lane_of: Callable[[str], str]) -> bool:
    release = fields.get(RELEASE) or {}
    if fields.get(FIELD) != "" or release.get("seat") != held:
        return False
    if by == SWARM:
        return release["by"] == OPERATOR
    named = SEAT.fullmatch(held)
    return release["by"] == by and lane_of(by) in (MASTER, named["lane"] if named else MASTER)
