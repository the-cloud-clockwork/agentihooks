import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.gates import log as gate_log
from scripts.swarm import dispatcher, metrics
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline
from scripts.tick.step import Write
from scripts.tick.steps import common, tasks
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit


class Ledger:
    def __init__(self, rows: dict[str, Any]) -> None:
        self.rows = rows
        self.comments: list[str] = []

    def update_task(self, slug: str, task_id: str, fields: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return {**self.rows[task_id], **fields}

    def comment(self, slug: str, task_id: str, text: str, by: str) -> None:
        self.comments.append(task_id)


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_a_reopened_saved_head_does_not_add_a_leave_missing_from_the_worker_snapshot(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate_log, "swarm_home", lambda: tmp_path)
    monkeypatch.setattr(metrics, "record", lambda table, found, now_ms: [])
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", autonomy="delegate", max_eng=1, max_ci=0))
    store.redis.set(store.key("sw", dispatcher.HEAD), json.dumps({"eng": ["c"]}))
    rows = {
        name: {"id": name, "title": name, "phase": "p1", "state": "open", "lane": "eng", "depends_on": deps}
        for name, deps in (("a", []), ("b", []), ("c", []), ("x", ["a", "b"]), ("y", ["a"]), ("z", ["a", "b", "c"]))
    }
    rows["c"].update(state="claimed", claimed_by="engineer")
    doc = {"overview": "o", "tasks": list(rows.values()), "phases": [{"id": "p1", "depends_on": []}]}
    ledger = Ledger(rows)
    head_steps = dispatcher._head_steps

    def reopen() -> None:
        assert common._reopen("sw", ledger, rows, "c")

    def reopened_steps(*args: Any, **kwargs: Any) -> Any:
        reopen()
        return head_steps(*args, **kwargs)

    monkeypatch.setattr(dispatcher, "_head_steps", reopened_steps)
    worker = cpu_worker.WORKER

    def run(name: str, payload: Any, deadline: Deadline) -> Any:
        reply = worker.run(name, payload, deadline)
        reopen()
        return reply

    monkeypatch.setattr(cpu_worker, "WORKER", SimpleNamespace(run=run))
    state = {"slug": "sw", "config": store.config("sw"), "store": store, "ledger": ledger, "doc": doc, "now_ms": 1}
    tick = SimpleNamespace(dispatcher=dispatcher)
    (write,) = tasks.rank_writes(tick, state.__getitem__, Deadline.after(60))
    assert isinstance(write, Write)
    actions = tasks._apply_ranking(store, write)

    assert rows["c"]["state"] == "open"
    assert rows["c"]["claimed_by"] == ""
    assert [action.split(":")[0] for action in actions] == ["put task a at the head of the eng claim queue"]
    assert ledger.comments == ["a"]
    assert json.loads(store.redis.get(store.key("sw", dispatcher.HEAD)))["eng"] == ["a"]
