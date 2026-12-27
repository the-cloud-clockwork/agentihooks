"""Live check that the installed admission view gives a task the intent line of the swarm lane it works in for its opening
prompt, and that a master's handoff lists the open lanes, over one ledger held in memory."""

from typing import Any
from unittest.mock import Mock

SLUG, INTENT = "probe", "probe intent"
PLAIN: dict[str, Any] = {"id": "plain", "title": "Plain"}
DEEP: dict[str, Any] = {"id": "deep", "title": "Deep"}
WAITING: dict[str, Any] = {"id": "waiting", "title": "Waiting", "swarm_lane": 2, "depends_on": ["deep"]}


def told() -> bool:
    """Whether a lane 1 task that lane 2 waits on reads the intent of lane 2, a task of lane 1 reads nothing, and the
    handoff names both lanes by weight, task count and intent, or no lane while only lane 1 holds work."""
    from scripts.swarm import admission_view, lane_lines, prompt
    from scripts.swarm.health import focus_check
    from scripts.swarm.store import SwarmConfig

    config = SwarmConfig(SLUG, "/probe", 1, 1, lane_weights=[60, 20, 20], lane_intents={2: INTENT})
    doc: dict[str, Any] = {"tasks": [PLAIN, DEEP, WAITING], "phases": []}

    def judged(_slug: str, name: str) -> dict[str, Any]:
        return focus_check.target(name, focus_check.view(doc, ""))

    def claims(_store: Any, _slug: str) -> Any:
        return lambda _task: False

    ledger, store = Mock(), Mock()
    ledger.tasks_where.return_value = []
    ledger.metadata.return_value = {}
    ledger.focus_verdicts.side_effect = judged
    store.config.return_value = config
    narrow = admission_view.Narrow(lambda: store, ledger, Mock(), claims=claims)

    def opening(task: dict[str, Any]) -> str:
        ledger.task.return_value = task
        line = narrow.task(SLUG, task["id"], Mock()).lane_line(task["id"])
        return prompt.build(SLUG, "/probe", "eng", "engineer@probe-0001", {**task, **line})

    def handoff(*tasks: dict[str, Any]) -> str:
        found = lane_lines.lines({**doc, "tasks": tasks}, config.lane_weights, config.lane_intents)
        return "\n".join(prompt.handoff_lines({"handoff_envelope": {"orders": [], lane_lines.OPEN: found}}))

    lanes = (
        f"\n{lane_lines.AT_HANDOFF}\nSwarm lane 1, weight 60, 1 unfinished task"
        f"\nSwarm lane 2, weight 20, 2 unfinished tasks: {INTENT}"
    )
    return (
        f"\nSwarm lane 2: {INTENT}\n" in opening(DEEP)
        and "Swarm lane" not in opening(PLAIN)
        and handoff(PLAIN, DEEP, WAITING).endswith(lanes)
        and "Swarm lane" not in handoff(PLAIN, DEEP)
    )
