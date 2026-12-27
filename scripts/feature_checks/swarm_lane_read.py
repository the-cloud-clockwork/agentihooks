"""Live check that the lane a master sets on a phase reaches its task and the review of that task, asked of the installed
ledger over one phase held in memory."""

from typing import Any, cast

from scripts.feature_checks import op_context_typed

MASTER, ENGINEER = "master@a1b2c3-0002", "engineer@a1b2c3-0003"


def reads() -> bool:
    """Whether a task with no lane reads 1, an engineer's lane is refused, a master's lane 2 on the phase is read by the
    task and its review, and lane 4 is no lane."""
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger_core, ledger_swarm_lane

    core = cast(Any, ledger_core)
    review = {"id": "review", "kind": "review", "description": "Review the change. Author task probe."}
    tasks: list[dict[str, Any]] = [{"id": "probe", "phase": "p1"}, review]
    doc: dict[str, Any] = {"phases": [{"id": "p1"}], "tasks": tasks}
    ctx = core.Context({"rev": 0, "stamps": {}, "events": [], "members": {}}, 1)

    def stored(by: str, lane: int) -> bool:
        op = {"op": "swarm_lane_set", "id": "lane", "by": by, "item": "phases/p1", "lane": lane}
        try:
            core.check_body({"ops": [op]})
        except ValueError:
            return False
        return core.apply_op(doc, op, ctx)

    def lanes() -> list[int]:
        return [ledger_swarm_lane.effective(task, doc) for task in tasks]

    before = lanes()
    answers = [stored(ENGINEER, 3), stored(MASTER, 2), stored(MASTER, 4)]
    return before == [1, 1] and answers == [False, True, False] and lanes() == [2, 2]
