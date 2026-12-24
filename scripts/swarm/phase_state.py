"""A phase's lifecycle, derived from stored facts only, so the tick, the CLI and the page cannot drift apart."""

from typing import Any

LABELS = {"out_of_scope": "Out of scope", "done": "Done", "building": "Building"}
WAITS = "Waits for phase "


def lifecycle(phase: dict[str, Any], doc: dict[str, Any]) -> str:
    return _lifecycle(phase, _done(doc.get("phases", [])))


def label(phase: dict[str, Any], doc: dict[str, Any]) -> str:
    return _label(phase, lifecycle(phase, doc), {p["id"]: p for p in doc.get("phases", [])})


def status(doc: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Each phase's state and label, from one done set and one phase map for the whole doc."""
    phases: list[dict[str, Any]] = doc.get("phases", [])
    done, by_id = _done(phases), {p["id"]: p for p in phases}
    found: dict[str, dict[str, str]] = {}
    for phase in phases:
        state = _lifecycle(phase, done)
        found[phase["id"]] = {"state": state, "label": _label(phase, state, by_id)}
    return found


def report(doc: dict[str, Any]) -> list[tuple[str, str, list[str]]]:
    """Each phase's id and state, with the open tasks an out of scope phase holds."""
    rows: list[tuple[str, str, list[str]]] = []
    for phase in doc.get("phases", []):
        state = lifecycle(phase, doc)
        mine = [t for t in doc["tasks"] if t.get("phase") == phase["id"] and not t.get("out_of_scope")]
        held = [t["id"] for t in mine if t.get("state") == "open"] if state == "out_of_scope" else []
        rows.append((phase["id"], state, held))
    return rows


def _done(phases: list[dict[str, Any]]) -> set[str]:
    return {p["id"] for p in phases if p.get("done")}


def _lifecycle(phase: dict[str, Any], done: set[str]) -> str:
    if phase.get("out_of_scope"):
        return "out_of_scope"
    if phase.get("done"):
        return "done"
    if any(dep not in done for dep in phase.get("depends_on") or []):
        return "waiting"
    return "building"


def _label(phase: dict[str, Any], state: str, by_id: dict[str, dict[str, Any]]) -> str:
    if state != "waiting":
        return LABELS[state]
    waits = [dep for dep in phase["depends_on"] if not by_id.get(dep, {}).get("done")]
    return WAITS + ", ".join(by_id.get(dep, {}).get("title") or dep for dep in waits)
