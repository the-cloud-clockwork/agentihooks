"""A phase's lifecycle, derived from stored facts only, so the tick, the CLI and the page cannot drift apart."""

from typing import Any

LABELS = {
    "out_of_scope": "Out of scope",
    "done": "Done",
    "building": "Building",
}
WAITS = "Waits for phase "


def lifecycle(phase: dict[str, Any], doc: dict[str, Any]) -> str:
    return _lifecycle(phase, _done(doc.get("phases", [])))


def label(phase: dict[str, Any], doc: dict[str, Any]) -> str:
    state = lifecycle(phase, doc)
    if state != "waiting":
        return LABELS[state]
    return _waits(phase, {p["id"]: p for p in doc.get("phases", [])})


def status(doc: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Each phase's state and label, from one done set and one phase map for the whole doc."""
    phases = doc.get("phases", [])
    done, by_id = _done(phases), {p["id"]: p for p in phases}
    found: dict[str, dict[str, str]] = {}
    for phase in phases:
        state = _lifecycle(phase, done)
        found[phase["id"]] = {"state": state, "label": _waits(phase, by_id) if state == "waiting" else LABELS[state]}
    return found


def report(doc: dict[str, Any]) -> list[tuple[str, str, list[str]]]:
    """Each phase's id, its state and the open tasks it keeps unclaimed, which only a phase out of scope does."""
    held: dict[str, list[str]] = {}
    for task in doc["tasks"]:
        if task.get("state") == "open" and not task.get("out_of_scope"):
            held.setdefault(task.get("phase", ""), []).append(task["id"])
    rows: list[tuple[str, str, list[str]]] = []
    for phase in doc.get("phases", []):
        state = lifecycle(phase, doc)
        rows.append((phase["id"], state, held.get(phase["id"], []) if state == "out_of_scope" else []))
    return rows


def _done(phases: list[dict[str, Any]]) -> set[str]:
    return {p["id"] for p in phases if p.get("done")}


def _lifecycle(phase: dict[str, Any], done: set[str]) -> str:
    if phase.get("out_of_scope"):
        return "out_of_scope"
    if phase.get("done"):
        return "done"
    return "waiting" if any(dep not in done for dep in phase.get("depends_on") or []) else "building"


def _waits(phase: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> str:
    waits = [dep for dep in phase["depends_on"] if not by_id.get(dep, {}).get("done")]
    return WAITS + ", ".join(by_id.get(dep, {}).get("title") or dep for dep in waits)
