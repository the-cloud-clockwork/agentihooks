"""The changed file cap a pull request passes before it is queued to merge."""

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

from hooks import config
from scripts.swarm.store import SwarmError


def max_files() -> int:
    return config.CODEREVIEW_FILELIMIT


def oversize(row: Mapping[str, Any], head: str, size: int, masters: Collection[str]) -> dict[str, Any]:
    value = row.get("batching_oversize")
    if not isinstance(value, dict):
        return {}
    decision: dict[str, Any] = {**value}
    if set(decision) != {"head", "files", "approved_by"}:
        return {}
    if decision["head"] != head or decision["files"] != size or str(decision["approved_by"]) not in masters:
        return {}
    return decision


def admission(
    raw: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    masters: Collection[str],
    current: Callable[[], int],
) -> dict[str, Any]:
    """The size evidence of the observed head, refused above the cap unless one of the rows, the tasks naming the pull
    request, carries a master's decision for exactly this head and size. GitHub can report a count measured from an
    old base, so a reported count above the cap gives way to ``current``, the count against the current base tip."""
    size = raw.get("changedFiles")
    if type(size) is not int or size < 1:
        raise SwarmError("delivery size is unverified; read unique changed files on the observed pull request head")
    if size > max_files():
        size = current()
    head = str(raw["headRefOid"])
    evidence: dict[str, Any] = {"head": raw["headRefOid"], "files": size}
    if size <= max_files():
        return evidence
    decision = next((found for row in rows if (found := oversize(row, head, size, masters))), None)
    if decision is None:
        raise SwarmError(
            f"delivery exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of {max_files()} changed files with {size}"
            " against current dev; send it to the master, whose checked decision for this head admits it"
        )
    return {**evidence, "oversize": decision}
