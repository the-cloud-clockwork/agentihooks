"""Live check that a fix waits while the cause it depends on is done as refuted, asked of the installed claim hold."""

from typing import Any

from scripts.feature_checks import op_context_typed


def held() -> bool:
    """Whether the hold names the refuted cause of a fix, lets a research task on it start and lets the fix start once
    its cause is proven."""
    refuted = {"refuted": "probe", "judged_by": "operator"}
    named = "it waits on task cause, closed as refuted: "
    return _hold("code", refuted).startswith(named) and not _hold("research", refuted) and not _hold("code", {})


def _hold(kind: str, proof: dict[str, str]) -> str:
    """Why a task of ``kind`` waits on a cause done with ``proof``, empty when it may start."""
    op_context_typed.importable()
    from scripts.swarm import claim_hold

    work: dict[str, Any] = {"id": "work", "kind": kind, "state": "open", "depends_on": ["cause"]}
    cause = {"id": "cause", "kind": "troubleshoot", "state": "done", "proof": proof}
    return claim_hold.waits(work, {"work": work, "cause": cause}, "probe")
