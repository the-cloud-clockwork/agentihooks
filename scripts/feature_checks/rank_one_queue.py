"""Live check that the installed rank pass reads the focus queue as often for forty open tasks as for four, and still
holds every task outside the focus."""

from typing import Any, cast
from unittest.mock import patch

SLUG = "probe"
FEW, MANY = 4, 40


def _doc(unfocused: int) -> dict[str, Any]:
    focus = {"id": "focus-f", "verb": "focus", "target": "tasks/f", "by": "operator", "at": 1, "reason": ""}
    rows: list[dict[str, Any]] = [{"id": "f"}, *({"id": f"t{n}"} for n in range(unfocused))]
    tasks = [{**row, "lane": "eng", "state": "open", "phase": "p1"} for row in rows]
    phases = [{"id": "p1", "title": "Build", "plan": "plans/a"}]
    return {"plans": [{"id": "a", "title": "A"}], "phases": phases, "slices": [], "tasks": tasks, "freezes": [focus]}


def _pass(unfocused: int) -> tuple[set[str], int]:
    from scripts.swarm import dispatcher, freeze
    from scripts.swarm_ledger.repository import hierarchy

    doc = _doc(unfocused)
    known = {task["id"]: task for task in doc["tasks"]}
    graph: dict[str, Any] = cast(Any, hierarchy).project(doc)[0]
    with patch.object(freeze, "admitted", wraps=freeze.admitted) as read:
        found = dispatcher._claimable(known, doc, graph, "", set(), SLUG)  # pyright: ignore[reportPrivateUsage]
    return found, read.call_count


def once() -> bool:
    return [_pass(unfocused) for unfocused in (FEW, MANY)] == [({"f"}, 1)] * 2
