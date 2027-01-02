from collections import Counter
from collections.abc import Iterable
from typing import Any

from scripts.ci_lab.grade_state import Slot, State
from scripts.ci_lab.objects import Objects, grade_prefix, unit_path
from scripts.ci_lab.outcomes import PASSED, UNGRADED, UNSTORED


def checks(state: State) -> dict[str, dict[str, Any]]:
    return {
        check: {
            "status": status,
            "conclusion": conclusion,
            **(
                {"outcomes": dict(Counter(state.units[ref].outcome for ref in state.gates[check]))}
                if check in state.gates
                else {}
            ),
        }
        for check, (status, conclusion) in state.posted.items()
    }


def coverage(slots: Iterable[Slot]) -> dict[str, dict[str, int]]:
    units = list(slots)
    result: dict[str, dict[str, int]] = {}
    for kind in ("static", "test"):
        selected = [slot for slot in units if slot.kind == kind]
        passed = sum(slot.outcome == PASSED for slot in selected)
        failed = sum(
            bool(slot.outcome) and slot.outcome != PASSED and slot.outcome not in UNGRADED for slot in selected
        )
        pending = sum(not slot.outcome for slot in selected)
        result[kind] = {
            "total": len(selected),
            "graded": passed + failed,
            "passed": passed,
            "failed": failed,
            "ungraded": len(selected) - passed - failed - pending,
            "pending": pending,
        }
    return result


def text(slots: Iterable[Slot]) -> str:
    lines: list[str] = []
    for kind, counts in coverage(slots).items():
        label = "Static checks" if kind == "static" else "Unit tests"
        detail = (
            f"{counts['graded']} of {counts['total']} units graded; "
            f"{counts['passed']} passed, {counts['failed']} failed, "
            f"{counts['ungraded']} ungraded, {counts['pending']} pending"
            if counts["total"]
            else "ungraded (no units)"
        )
        lines.append(f"\n{label}: {detail}")
    return "".join(lines)


def reports(objects: Objects, state: State) -> list[dict[str, str]]:
    prefix = f"{grade_prefix(state.run)}units/"
    records = set(objects.keys(prefix))
    result: list[dict[str, str]] = []
    for slot in state.units.values():
        if not slot.outcome:
            continue
        record = f"{prefix}{slot.key}.json"
        path = record if record in records else ""
        if not path and slot.outcome not in UNSTORED:
            path = unit_path(slot.kind, slot.key, "report")
        if path:
            result.append({"kind": slot.kind, "key": slot.key, "outcome": slot.outcome, "url": f"/{path}"})
    return result


def fields(state: State, objects: Objects) -> dict[str, object]:
    return {"coverage": coverage(state.units.values()), "unit_reports": reports(objects, state)}
