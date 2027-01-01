from typing import Any
from unittest.mock import Mock, patch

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
    from scripts.swarm import claim_order, dispatcher

    small = {"id": "small", "kind": "code", "state": "open", "difficulty": "S"}
    work = {"id": "work", "kind": kind, "state": "open", "depends_on": ["small", "piece"]}
    rows = {"small": small, "work": work, "piece": piece}
    doc = {"tasks": list(rows.values()), "phases": []}
    return (
        claim_order.key(rows, "")(small)[4] == (not finished)
        and ("work" in dispatcher.guarded(doc, "")) == finished
        and _stall(work, rows) == finished
    )


def _stall(work: dict[str, Any], rows: dict[str, Any]) -> bool:
    from scripts.swarm import stall_watch

    watch = Mock(spec=stall_watch.Watch, store=Mock(), slug="probe", environ={})
    watch.store.redis.hgetall.return_value = {}
    watch.store.redis.smembers.return_value = set()
    watch.store.redis.hkeys.return_value = []
    held = {**work, "state": "pr", "pr_url": "https://github.com/o/r/pull/1", "depends_on": ["piece"]}
    with (
        patch.object(stall_watch, "InboxStore"),
        patch.object(stall_watch, "Mail"),
        patch.object(stall_watch, "_pull_request", return_value=[]) as pull,
        patch.object(stall_watch, "_unclaimed", return_value=[]),
        patch.object(stall_watch, "_escalate", return_value=[]),
        patch.object(stall_watch, "_keep_alerted"),
    ):
        stall_watch.stall_pass(watch, {"tasks": [held, rows["piece"]]})
    return pull.called
