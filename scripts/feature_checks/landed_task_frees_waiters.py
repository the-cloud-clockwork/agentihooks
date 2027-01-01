"""Live check that a piece on dev that only waits for its fresh check frees the tasks behind it, asked of the installed
claim hold."""

from typing import Any

from scripts.feature_checks import op_context_typed

LINK = f"https://github.com/o/r/commit/{'c' * 40}"


def freed() -> bool:
    """Whether a code task behind a landed piece may start, while an ops task behind it and a code task behind a
    reopened piece wait."""
    named = "it waits on task piece"
    return _hold("code", LINK) == "" and _hold("ops", LINK) == named and _hold("code", "") == named


def _hold(kind: str, link: str) -> str:
    """Why a task of ``kind`` waits on a piece that landed by ``link``, empty when it may start."""
    op_context_typed.importable()
    from scripts.swarm import claim_hold, fresh_proof

    work: dict[str, Any] = {"id": "work", "kind": kind, "state": "open", "depends_on": ["piece"]}
    piece = {"id": "piece", "state": "open", "awaiting": fresh_proof.FRESH, "pr_url": link}
    return claim_hold.waits(work, {"work": work, "piece": piece}, "probe")
