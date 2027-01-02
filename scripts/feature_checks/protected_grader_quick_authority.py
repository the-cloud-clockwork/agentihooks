"""Live check that the installed protected grader refuses a gate that drops its read of the quick lab authority job."""

from typing import Any, cast

GATE = "lint"


def refused() -> bool:
    """Whether the grader takes a gate that keeps its read of the quick job and refuses one that lost it."""
    from scripts import gate_protected

    grader = cast(Any, gate_protected)
    verdict = {"outputs": {"authoritative": "yes"}, "steps": [{"id": "authority", "run": "read"}, {"id": "verdict"}]}
    clause = grader._gate_clause(grader.LAB_AUTHORITY_PREFIX, GATE)
    reads = {"needs": [grader.LAB_AUTHORITY_JOB], "if": f"${{{{ !cancelled() && {clause} }}}}"}
    base = {grader.LAB_VERDICT_JOB: verdict, grader.LAB_AUTHORITY_JOB: grader._authority_cut(verdict), GATE: reads}
    dropped = {**base, GATE: {**reads, "if": "${{ !cancelled() }}"}}
    gate = {"needs": [GATE]}
    return not grader._lab_problems(base, base, gate) and len(grader._lab_problems(base, dropped, gate)) == 1
