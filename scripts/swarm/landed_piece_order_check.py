from typing import Any
from unittest.mock import Mock

from scripts.feature_checks import op_context_typed


def holds() -> bool:
    op_context_typed.importable()
    piece = {"id": "piece", "state": "open", "awaiting": "fresh", "pr_url": f"https://github.com/o/r/commit/{'c' * 40}"}
    return all(
        (
            _case("code", piece, True),
            _case("ops", piece, False),
            _case("code", {**piece, "awaiting": "fix"}, False),
            _case("ops", {**piece, "state": "done"}, True),
        )
    )


def _case(kind: str, piece: dict[str, Any], finished: bool) -> bool:
    from scripts.swarm import claim_order, dispatcher, stall_watch

    small = {"id": "small", "kind": "code", "state": "open"}
    work = {"id": "work", "kind": kind, "state": "open", "depends_on": ["small", "piece"]}
    rows = {"small": small, "work": work, "piece": piece}
    watch = Mock(spec=stall_watch.Watch)
    return (
        claim_order._unblocks(small, rows, {"small": ["work"]}) == finished
        and dispatcher._merged(work, rows) == (["piece"] if finished else [])
        and stall_watch._waiting(watch, {**work, "depends_on": ["piece"]}, rows) == (not finished)
        and watch.mock_calls == []
    )
