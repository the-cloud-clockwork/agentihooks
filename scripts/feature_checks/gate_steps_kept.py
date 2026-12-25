"""Live check that a release gate is graded with the steps of the graded commit, and that a commit which drops or
silences a check step is refused without a record, over workflows held in memory."""

from collections.abc import Mapping
from typing import Any

KEPT = {"name": "Kept check", "run": "python -m scripts.kept"}
ADDED = {"name": "New check", "run": "python -m scripts.new"}
DROPPED = "lint/kept-check is gone"
SILENCED = "lint/kept-check got continue-on-error"


def _workflows(*steps: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {"test.yml": {"jobs": {"lint": {"steps": list(steps)}}}}


def _graded(*steps: Mapping[str, Any]) -> list[str]:
    """The steps the lab grades at a gate of a commit with these steps against a base with the kept one."""
    import json
    from dataclasses import replace

    from scripts.ci_lab import head_steps
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.static_gates import WORKFLOW, discover
    from scripts.ci_lab.units import Priority

    base, head = _workflows(KEPT), _workflows(*steps)
    text = json.dumps(head["test.yml"])
    commit = head_steps.Commit("head", {WORKFLOW.as_posix()}, lambda *_: text, lambda: head)
    request = replace(GradeRequest("repo", "head", "base", Priority.PULL_REQUEST, "actor", False), gate=True)
    known = discover(json.dumps(base["test.yml"]), {}, base)
    return sorted(gate.name for gate in head_steps.plan(request, known, ((), ()), (), commit).graded)


def held() -> bool:
    """Whether the lab grades the added step beside the kept one, also when the commit drops it, and a dropped and a
    silenced step are each refused with a record that lets the loss through once it is filled in."""
    import json

    from scripts import kept_steps

    base = _workflows(KEPT)
    lost = {DROPPED: _workflows(ADDED), SILENCED: _workflows({**KEPT, "continue-on-error": True})}
    refused: list[bool] = []
    for said, head in lost.items():
        [line] = kept_steps.lost(base, head)[1] or [""]
        record = {**json.loads(line.partition(": ")[2] or "{}"), "task": "t-check", "reason": "retired"}
        refused.append(line.startswith(said) and kept_steps.lost(base, head, json.dumps([record])) == ([], []))
    both = ["lint/kept-check", "lint/new-check@head"]
    return all(refused) and _graded(KEPT, ADDED) == both and _graded(ADDED) == both
