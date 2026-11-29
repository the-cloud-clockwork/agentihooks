import json
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import thin_task

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "tests" / "swarm_ledger" / "repository_requests.json"
REVISION = ROOT / "tests" / "fixtures" / "swarm_v2" / "task-revision.json"


def corpus_claims() -> list[Any]:
    requests: list[dict[str, Any]] = json.loads(CORPUS.read_text())
    ops: list[dict[str, Any]] = [op for request in requests for op in request.get("ops", [])]
    claimed = {
        op["item"].removeprefix("tasks/")
        for op in ops
        if op["op"] == "task_update" and (op["fields"].get("state") == "claimed" or op["fields"].get("claimed_by"))
    }
    return [
        pytest.param(
            {"id": op["task"], "description": op["description"], "lane": op["lane"]}, id=f"corpus-{op['task']}"
        )
        for op in ops
        if op["op"] == "task_add" and op["task"] in claimed
    ]


def revision_specifications() -> list[Any]:
    fixture: dict[str, Any] = json.loads(REVISION.read_text())
    spec = {"id": "revision", **fixture["spec"]}
    return [
        pytest.param(spec, id="revision-first"),
        pytest.param({**spec, "description": fixture["edited_description"]}, id="revision-edited"),
    ]


def test_the_store_corpus_claims_a_task_it_adds() -> None:
    assert [param.id for param in corpus_claims()] == ["corpus-t1"]


@pytest.mark.parametrize("task", [*corpus_claims(), *revision_specifications()])
def test_a_positive_claim_specification_passes_the_thin_rule(task: dict[str, Any]) -> None:
    assert thin_task.thin(task) == []
