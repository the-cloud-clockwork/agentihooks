"""Whether a task is a fix, a feature or a diagnostic, who may say so, and the feature restriction it drives.

Only a planning seat sets the class. A fix names the proven cause or failing behaviour it repairs. A task in the
swarm, tick, hive, gates or ledger areas that carries no class counts as a feature, and features there wait while the
weekly count of landings on dev has not recovered above its floor, unless the operator ordered the task or its phase or
the phase carries his doc.
"""

import time
from collections.abc import Callable
from typing import Any, cast

FIELD = "change"
REPAIRS = "repairs"
CHECK = "fresh_check"
GUARDED = (FIELD, REPAIRS, CHECK)
FIX = "fix"
FEATURE = "feature"
DIAGNOSTIC = "diagnostic"
CLASSES = (FIX, FEATURE, DIAGNOSTIC)
OPERATOR = "operator"
PLANNING_LANES = ("master", "slave", "plan", "dispatch")
AREAS = ("scripts/swarm/", "scripts/tick/", "scripts/hive/", "scripts/gates/", "scripts/swarm_ledger/")
AREA_FIELDS = ("territory", "intended_files")
TRIMMED = "trimmed"
VERDICT_TTL_S = 60
RESTRICTED = (
    "it is a feature in the swarm, tick, hive, gates or ledger areas, held until a complete week shows more than "
    "{floor} landings on dev, each one push that adds a changelog note"
)
DOC_PHASES = "p-doc-"
_cached: dict[str, tuple[float, bool]] = {}


def check(fields: dict[str, Any]) -> None:
    """Refuse a malformed class or repaired cause in an op's fields."""
    if FIELD in fields and fields[FIELD] not in ("", *CLASSES):
        raise ValueError(f"change must be one of {', '.join(CLASSES)}, or empty to clear it")
    if REPAIRS in fields and not isinstance(fields[REPAIRS], str):
        raise ValueError("repairs must name the proven cause or failing behaviour the fix repairs")


def planning_seat(by: str, lane_of: Callable[[str], str]) -> bool:
    """Whether the writer is the operator, a master, a slave, a planner or a dispatcher."""
    return by == OPERATOR or lane_of(by) in PLANNING_LANES


def write_refusal(task: dict[str, Any], fields: dict[str, Any], by: str, lane_of: Callable[[str], str]) -> str:
    """Why a write that sets the class, the repaired cause or the fresh check is refused, empty when it may land."""
    touched = set(GUARDED) & fields.keys()
    if touched and not planning_seat(by, lane_of):
        return f"{by} cannot set {' or '.join(sorted(touched))}: only a master, planner or dispatcher classes a task"
    after = {**task, **fields}
    if touched and task.get(FIELD) == FIX and (task.get("pr_url") or task.get("awaiting") == "fresh"):
        if after.get(FIELD) != FIX or (task.get(CHECK) and after.get(CHECK) != task.get(CHECK)):
            return "a fix with a pull request keeps its class and fresh check until a fresh session proves it"
    if touched and after.get(FIELD) == FIX and not str(after.get(REPAIRS, "")).strip():
        return "a fix must name the proven cause or failing behaviour it repairs: set repairs=<cause>"
    return ""


def in_areas(task: dict[str, Any]) -> bool:
    """Whether the task's territory or intended files reach the swarm, tick, hive, gates or ledger code."""
    listed: list[Any] = [path for name in AREA_FIELDS for path in cast(list[Any], task.get(name) or [])]
    paths = [f"{str(path).lstrip('./').rstrip('/')}/" for path in listed]
    return any(path.startswith(AREAS) for path in paths)


def classify(task: dict[str, Any]) -> str:
    """The task's class: its recorded one, else feature inside the five areas, else empty."""
    recorded = task.get(FIELD) or ""
    if recorded:
        return recorded
    return FEATURE if in_areas(task) else ""


def held(task: dict[str, Any], recovered: bool) -> bool:
    """Whether the restriction holds the task from a new claim before recovery: an unclaimed feature in the areas, or
    a recorded feature that names no files to place it outside them."""
    if recovered or task.get("claimed_by") or classify(task) != FEATURE:
        return False
    return in_areas(task) or not any(task.get(name) for name in AREA_FIELDS)


def recovered(read: Callable[[], bool] | None = None, now: float | None = None) -> bool:
    """The cached recovery verdict, read again after its time to live; an unreadable verdict is not recovered."""
    now = time.time() if now is None else now
    kept = _cached.get("verdict")
    if kept is not None and now - kept[0] < VERDICT_TTL_S:
        return kept[1]
    try:
        found = (read or _read)()
    except Exception:
        found = False
    _cached["verdict"] = (now, found)
    return found


def _read() -> bool:
    from scripts.swarm import delivery_week
    from scripts.swarm import store as stores

    module: Any = stores
    store: Any = module.connect()
    return delivery_week.recovered(store.redis)


def ordered(task: dict[str, Any], doc: dict[str, Any]) -> bool:
    """Whether the task sits in a phase of the operator's doc, or it or its open phase carries his order mark."""
    from scripts.swarm import orders

    if str(task.get("phase") or "").startswith(DOC_PHASES) or orders.marked(task) is not None:
        return True
    phases: list[dict[str, Any]] = doc.get("phases") or []
    return any(
        phase.get("id") == task.get("phase") and orders.marked(phase) is not None and not orders.closed(phase)
        for phase in phases
    )


def reason(task: dict[str, Any], doc: dict[str, Any]) -> str:
    """The claim hold text for a task the restriction holds, empty otherwise, for work the operator ordered and in a
    trimmed document, whose phases are missing; the verdict is read only for a candidate."""
    from scripts.swarm import delivery_week

    if doc.get(TRIMMED) or not held(task, False) or ordered(task, doc) or not held(task, recovered()):
        return ""
    return RESTRICTED.format(floor=delivery_week.FLOOR)


def assignment_refusal(task: dict[str, Any], fields: dict[str, Any], doc: dict[str, Any]) -> str:
    """Why handing an unclaimed feature in the areas to an agent is refused while the restriction holds."""
    if not fields.get("claimed_by") or task.get("claimed_by"):
        return ""
    held_reason = reason({**task, **{k: v for k, v in fields.items() if k != "claimed_by"}}, doc)
    return f"tasks/{task.get('id')} cannot be claimed: {held_reason}" if held_reason else ""
