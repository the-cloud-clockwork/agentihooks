import json
import pickle
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import dispatcher
from scripts.swarm.store import RedisStore
from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline
from scripts.tick.steps import tasks
from tests.tick import test_rank_characterisation as pinned
from tests.tick import test_rank_worker_equivalence as equivalence

pytestmark = pytest.mark.unit
store = pinned.store


def _terminal() -> dict[str, Any]:
    return {
        "id": "completed",
        "state": "done",
        "done": True,
        "out_of_scope": False,
        "merged_into": "",
        "depends_on": ["a"],
        "parked_on": ["b"],
        "phase": "p1",
        "slice": "s1",
        "kind": "code",
        "lane": "ci",
        "enhances": "p2",
        "enhancement": True,
        "pr_url": "https://github.com/example/project/pull/1",
        "awaiting": "release",
        "contract": {"after_at": 10},
        "rank": "normal",
        "profile": "engineer",
        "follow_up": True,
        "ordered": {"at": 5},
        "applied_at": 20,
        "after_release": "v1.5.0",
    }


def _document() -> dict[str, Any]:
    terminal = {**_terminal(), "description": "unused history", "proof": {"output": "long output"}}
    terminal["contract"]["notes"] = "unused contract"
    terminal["ordered"]["quote"] = "unused order"
    return pinned.doc(
        [terminal, *pinned.ladder()],
        plans=[{"id": "plan", "depends_on": [], "description": "unused plan"}],
        phases=[
            {
                "id": "p1",
                "plan": "plan",
                "depends_on": [],
                "done": False,
                "out_of_scope": False,
                "planning": "manual",
                "review": {"state": "approved", "notes": "unused review"},
                "ordered": {"at": 1, "quote": "unused order"},
                "title": "Work",
                "description": "unused phase",
            }
        ],
        slices=[{"id": "s1", "phase": "p1", "depends_on": [], "description": "unused slice"}],
        freezes=[{"target": "tasks/completed", "verb": "freeze", "by": "operator", "quote": "hold", "at": 1}],
        watched_focus=["tasks/a"],
        frozen_ids=["completed"],
        _meta={
            "stamps": {
                "tasks/a/rank": {"by": "operator", "at": 1},
                "tasks/b/rank": {"by": "swarm:dispatcher", "at": 2},
                "tasks/completed/description": {"by": "operator"},
            },
            "history": "unused metadata",
        },
        comments=[{"text": "unused ledger history"}],
    )


@pytest.mark.feature("rank-worker-payload-bounded")
def test_seven_thousand_completed_tasks_fit_the_actual_worker_job_and_keep_parent_records(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = pinned.doc(
        [pinned.task(f"old-{i}", state="done", description=f"{i}:" + "x" * 10000) for i in range(7000)]
        + pinned.ladder()
    )
    found = dispatcher.Gathered(
        pinned.SLUG, store.config(pinned.SLUG), source, pinned.NOW, None, None, {}, [], frozenset()
    )
    assert len(pickle.dumps((cpu_worker.RANK, found))) > cpu_worker.PAYLOAD_LIMIT
    parents = []

    def run(name: str, payload: dispatcher.Gathered, deadline: Deadline) -> cpu_worker.Reply:
        assert name == cpu_worker.RANK
        assert len(pickle.dumps((name, payload))) < cpu_worker.PAYLOAD_LIMIT
        assert len(payload.doc["tasks"]) == len(source["tasks"])
        return cpu_worker.Reply({}, 42, 0.1)

    def build(saved: Any, ledger: Any, parent: dispatcher.Gathered, plan: Any) -> Any:
        parents.append(parent)
        return SimpleNamespace(head=None)

    monkeypatch.setattr(dispatcher, "rank_gather", lambda *args, **kwargs: found)
    monkeypatch.setattr(dispatcher, "rank_build", build)
    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    state = {
        "store": store,
        "slug": pinned.SLUG,
        "config": found.config,
        "doc": source,
        "now_ms": pinned.NOW,
        "ledger": None,
    }
    tasks.rank_writes(SimpleNamespace(dispatcher=dispatcher), state.__getitem__, Deadline.after(60))
    assert parents == [found]
    assert parents[0].doc is source
    assert source["tasks"][0]["description"] == "0:" + "x" * 10000


@pytest.mark.feature("rank-worker-payload-bounded")
@pytest.mark.parametrize("autonomy", ["delegate", "full", "assist", "manual"])
@pytest.mark.parametrize("source", [pinned.operator_ranked(), equivalence._stacked(), _document()])
def test_projected_and_full_rank_plans_are_equal(store: RedisStore, autonomy: str, source: dict[str, Any]) -> None:
    store.update(pinned.SLUG, autonomy=autonomy, max_eng=3, max_ci=1)
    original = deepcopy(source)
    found = dispatcher.Gathered(
        pinned.SLUG,
        store.config(pinned.SLUG),
        source,
        pinned.NOW,
        json.dumps({"eng": ["c"], "ci": []}),
        "capacity",
        {},
        ["v1.6.0"],
        frozenset({("a", "y")}),
    )
    projected = getattr(dispatcher, "rank_payload")(found)
    assert dispatcher.rank_plan(projected) == dispatcher.rank_plan(found)
    assert replace(projected, doc=found.doc) == found
    assert source == original


@pytest.mark.feature("rank-worker-payload-bounded")
def test_payload_retains_terminal_relationships_and_only_consumed_document_fields(store: RedisStore) -> None:
    source = _document()
    original = deepcopy(source)
    found = dispatcher.Gathered(
        pinned.SLUG, store.config(pinned.SLUG), source, pinned.NOW, None, None, {}, [], frozenset()
    )
    projected = getattr(dispatcher, "rank_payload")(found).doc
    assert projected["tasks"][0] == _terminal()
    assert projected["tasks"][1:] == source["tasks"][1:]
    assert projected["plans"] == [{"id": "plan", "depends_on": []}]
    assert projected["slices"] == [{"id": "s1", "phase": "p1", "depends_on": []}]
    assert projected["phases"] == [
        {k: v for k, v in source["phases"][0].items() if k != "description"}
        | {"review": {"state": "approved"}, "ordered": {"at": 1}}
    ]
    assert projected["freezes"] == [{"target": "tasks/completed", "verb": "freeze", "by": "operator", "quote": "hold"}]
    assert projected["watched_focus"] == ["tasks/a"]
    assert projected["frozen_ids"] == ["completed"]
    assert projected["_meta"] == {
        "stamps": {"tasks/a/rank": {"by": "operator"}, "tasks/b/rank": {"by": "swarm:dispatcher"}}
    }
    assert set(projected) == {"tasks", "plans", "phases", "slices", "freezes", "watched_focus", "frozen_ids", "_meta"}
    assert source == original
