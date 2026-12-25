"""The fresh session check that an older copy of an agent record never replaces the recorded launch."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any
from unittest.mock import Mock, patch


def recorded_launch_kept() -> bool:
    """Whether an agent record written from a copy read before its launch, or before a later launch of the same session,
    keeps the recorded launch, a finished state in such a copy still lands, and a resume replaces the launch."""
    from scripts.swarm import lease
    from scripts.swarm.execution import ExecutionRegistry
    from scripts.swarm.store import AgentRecord

    early = AgentRecord(
        "probe",
        "eng",
        "probe",
        state="starting",
        started_at=1,
        seat="eng-1@probe",
        execution_id="probe",
        generation=1,
    )
    launched = replace(early, state="working", pane_id="w1:p1", launched_at=2)
    resumed = replace(launched, pane_id="w2:p1", launched_at=3)

    def landed(held: AgentRecord, copy: AgentRecord) -> AgentRecord:
        doc: dict[str, Any] = {"executions": {"probe": held.row()}, "archive": {}, "intents": {}}

        def fenced(_store: object, _slug: str, _epoch: object, change: Callable[[dict[str, Any]], Any]) -> Any:
            return change(doc)

        with patch.object(lease, "fenced", fenced):
            ExecutionRegistry(Mock()).update("probe", copy)
        return AgentRecord(**doc["executions"]["probe"])

    return (
        landed(launched, early) == launched
        and landed(launched, replace(early, state="launching")) == launched
        and landed(launched, replace(early, state="finished")) == replace(launched, state="finished")
        and landed(launched, resumed) == landed(resumed, launched) == resumed
    )
