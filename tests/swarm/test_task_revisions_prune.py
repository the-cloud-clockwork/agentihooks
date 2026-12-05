"""The swarm status reply's task revisions stay bounded as closed tasks accumulate (feature-map: ledger-page-reply-size)."""

import pytest

from scripts.swarm import lifecycle, status
from scripts.swarm_ledger.api import resources
from tests.swarm.test_commands import store

__all__ = ["store"]


def _state(live: int, done: int) -> dict:
    tasks = [{"id": f"t-live-{n}", "state": "open"} for n in range(live)]
    tasks += [{"id": f"t-done-{n}", "state": "done", "done": True} for n in range(done)]
    stamps = {f"tasks/{task['id']}/state": {"rev": n} for n, task in enumerate(tasks)}
    return {"tasks": tasks, "_meta": {"stamps": stamps, "events": []}}


@pytest.mark.feature("lifecycle-control-live-task-revisions")
def test_live_revisions_keeps_only_tasks_that_are_not_done_or_out_of_scope() -> None:
    tasks = [
        {"id": "t-open", "state": "open"},
        {"id": "t-done", "state": "done", "done": True},
        {"id": "t-out", "state": "open", "out_of_scope": True},
    ]
    stamps = {f"tasks/{task['id']}/state": {"rev": 1} for task in tasks}
    assert lifecycle.live_revisions(stamps, tasks) == {"t-open": 1}


@pytest.mark.feature("ledger-page-reply-size")
def test_task_revisions_of_a_production_sized_swarm_reply_fits_one_reply(store):
    state = _state(live=3000, done=12000)
    report = status.status_report(store, "sw", state)
    assert len(report["task_revisions"]) == 3000
    assert "t-live-0" in report["task_revisions"]
    assert "t-done-0" not in report["task_revisions"]
    collections = {key: item for key, item in report.items() if isinstance(item, list)}
    data = {key: item for key, item in report.items() if key not in collections}
    reply = {"data": data, "revision": resources.revision(data), "collections": list(collections)}
    assert resources.reply_size(reply) < resources.MAX_REPLY
