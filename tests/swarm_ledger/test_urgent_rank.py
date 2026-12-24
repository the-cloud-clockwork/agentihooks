import pytest

from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger import ledger_freezes, ledger_rank, ledger_tasks, new_ledger
from tests.swarm_ledger import legacy_page

SLUG = "urgentrank-2026-01-01"
MASTER = "master@abcdef-0001"


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path)
    monkeypatch.setitem(core.EXTENSION_OPS, "task_add", ledger_tasks)
    monkeypatch.setitem(core.EXTENSION_OPS, "task_update", ledger_tasks)
    monkeypatch.setitem(core.EXTENSION_OPS, "task_rank", ledger_rank)
    monkeypatch.setitem(core.EXTENSION_OPS, "freeze_set", ledger_freezes)
    phases = [{"title": "one", "description": "d"}, {"title": "two", "description": "d", "depends_on": [1]}]
    content = {"title": "Demo", "overview": "o", "sources": [], "phases": phases}
    html_path, _ = legacy_page.paths(SLUG, core)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765), encoding="utf-8")
    seeds = [
        {"op": "task_add", "id": "seed-1", "by": "swarm", "task": "t1", "title": "a", "lane": "eng", "phase": "p1"},
        {"op": "task_add", "id": "seed-2", "by": "swarm", "task": "t2", "title": "b", "lane": "eng", "phase": "p2"},
    ]
    core.sync(
        SLUG, ops=[{"description": "word " * 40 + "\nProof: the stored outcome passes.", **seed} for seed in seeds]
    )


def rank_of(state, task_id):
    return next(t for t in state["tasks"] if t["id"] == task_id).get("rank")


def sync(op):
    core.check_op(op)
    return core.sync(SLUG, ops=[op])


def update(task_id, fields, n=1):
    return sync({"op": "task_update", "id": f"up-{n}", "by": MASTER, "item": f"tasks/{task_id}", "fields": fields})


def freeze_phase_one():
    return sync({"op": "freeze_set", "id": "fz-1", "verb": "freeze", "target": "phases/p1", "reason": "hold"})


@pytest.mark.parametrize("rank", ["urgent", "next"])
def test_the_master_makes_a_task_in_a_waiting_phase_urgent(rank: str) -> None:
    state, rejected = update("t2", {"rank": rank})
    assert (rejected, rank_of(state, "t2")) == ([], "urgent")


def test_a_high_rank_in_a_waiting_phase_still_lands():
    state, rejected = update("t2", {"rank": "high"})
    assert (rejected, rank_of(state, "t2")) == ([], "high")


def test_an_urgent_rank_in_a_building_phase_lands():
    state, rejected = update("t1", {"rank": "urgent"})
    assert (rejected, rank_of(state, "t1")) == ([], "urgent")
    state, rejected = sync({"op": "task_rank", "id": "pr-2", "item": "tasks/t1", "rank": "urgent", "by": MASTER})
    assert (rejected, rank_of(state, "t1")) == ([], "urgent")


def test_a_task_moving_out_of_a_waiting_phase_may_become_urgent_in_one_update():
    state, rejected = update("t2", {"rank": "urgent", "phase": "p1"})
    assert (rejected, rank_of(state, "t2")) == ([], "urgent")


def test_a_claimed_task_in_a_waiting_phase_may_still_be_made_urgent():
    update("t2", {"state": "claimed", "claimed_by": "engineer@abcdef-0002"})
    state, rejected = update("t2", {"rank": "urgent"}, 2)
    assert (rejected, rank_of(state, "t2")) == ([], "urgent")


def test_an_unrelated_update_to_a_held_urgent_task_still_lands():
    update("t1", {"rank": "urgent"})
    freeze_phase_one()
    state, rejected = update("t1", {"description": "renamed"}, 2)
    assert rejected == []
    assert next(t for t in state["tasks"] if t["id"] == "t1")["description"] == "renamed"


def test_an_urgent_rank_outside_the_focus_lands_because_urgent_tasks_skip_the_focus():
    _, rejected = sync({"op": "freeze_set", "id": "fc-1", "verb": "focus", "target": "phases/p2", "reason": "rush"})
    assert rejected == []
    state, rejected = update("t1", {"rank": "urgent"})
    assert (rejected, rank_of(state, "t1")) == ([], "urgent")


def test_an_urgent_task_add_without_a_phase_lands() -> None:
    add = {"op": "task_add", "by": MASTER, "title": "c", "lane": "eng", "rank": "urgent"}
    state, rejected = sync({**add, "id": "add-2", "task": "t4"})
    assert (rejected, rank_of(state, "t4")) == ([], "urgent")
