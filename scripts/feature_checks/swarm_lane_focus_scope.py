"""Live check that the installed swarm holds other work under a focus only in the swarm lanes where the focus covers
open work, asked over one ledger held in memory."""

from typing import Any

LANES = {"hot": 1, "cold": 1, "page": 2, "style": 2, "guide": 3}
HELD = {("hot",): ["cold"], ("page",): ["style"], ("hot", "page"): ["cold", "style"]}


def scoped() -> bool:
    """Whether a focus on lane 1 work holds only lane 1, one on lane 2 work only lane 2 and both together hold both,
    and only the focused task is sent to the seats."""
    from scripts.swarm import claim_hold, focus_push
    from scripts.swarm_ledger.repository import hierarchy

    tasks: list[dict[str, Any]] = [{"id": name, "state": "open", "swarm_lane": lane} for name, lane in LANES.items()]

    def ledger(targets: tuple[str, ...]) -> dict[str, Any]:
        focus = [{"verb": "focus", "target": f"tasks/{name}", "by": "operator"} for name in targets]
        return {"plans": [], "phases": [], "slices": [], "tasks": tasks, "freezes": focus}

    def held(doc: dict[str, Any]) -> list[str]:
        graph: dict[str, Any] = hierarchy.project(doc)[0]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        return [task["id"] for task in tasks if claim_hold.focused(task, doc, graph, "")]

    return {targets: held(ledger(targets)) for targets in HELD} == HELD and focus_push.ids(ledger(("hot",))) == ["hot"]
