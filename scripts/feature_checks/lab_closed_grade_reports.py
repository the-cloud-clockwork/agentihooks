"""Live check that a closed grade of the lab still names its failed and lost units with the links of their reports, over
a made up object store."""

from typing import cast
from unittest.mock import Mock


def linked() -> bool:
    from scripts.ci_lab import grade_coverage, outcomes
    from scripts.ci_lab.grade_state import Flags, Slot, State
    from scripts.ci_lab.objects import Objects, grade_prefix, unit_path

    failed, lost, pending = (f"test-v1-{digit * 64}" for digit in "abc")
    record = f"{grade_prefix('run')}units/{lost}.json"
    objects = cast(Objects, Mock(keys=Mock(return_value=[record])))
    results = {failed: outcomes.FAILED, lost: outcomes.CANNOT_RUN, pending: ""}
    links = {failed: unit_path("test", failed, "report"), lost: record}
    state = State("run", "o/r", "head", "base", 1, "queue", "tree", "grader", Flags(), {}, [])
    state.units = {key: Slot("test", key, [], outcome=outcome) for key, outcome in results.items()}
    state.superseded, state.conclusion = True, "failure"
    return grade_coverage.fields(state, objects)["unit_reports"] == [
        {"kind": "test", "key": key, "outcome": results[key], "url": f"/{path}"} for key, path in links.items()
    ]
