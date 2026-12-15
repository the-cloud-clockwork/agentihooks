from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.gates import talk


@pytest.mark.feature("reviewer-worker-gates")
@pytest.mark.parametrize("lane", ["eng", "ci", "review"])
def test_worker_lanes_talk_past_the_budget_and_are_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    name = "reviewer@100001-0001"
    monkeypatch.setattr("scripts.swarm.naming.lane_of", lambda by: lane)
    monkeypatch.setattr("scripts.swarm.naming.resolve_name", lambda by: by)
    counted: list[str] = []
    progress = SimpleNamespace(read=lambda by: SimpleNamespace(outcome_at=1, talk=talk.BUDGET), talk=counted.append)
    monkeypatch.setattr(talk.Budget, "_marks", lambda self: progress)
    monkeypatch.setattr(talk.Budget, "_exempt", lambda self, doc, by, ctx: False)
    ctx = SimpleNamespace(at=1000, refused=[])
    apply = Mock(return_value=True)
    op = {"op": "add", "thread": "chat", "by": name, "text": "update"}
    assert talk.Budget("sw", home=tmp_path).apply({"tasks": []}, op, ctx, apply)
    assert (ctx.refused, counted) == ([], [name])
    apply.assert_called_once()
