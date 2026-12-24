"""A task held for a slave seat sits in the slave lane: no worker lane is given it and it raises no blocked priority,
while a slave agent takes and closes it."""

from typing import Any

import pytest

from scripts.events import memory
from scripts.events.config import BusConfig, QueuePolicy
from scripts.swarm import capacity, dispatcher, fresh_proof, readiness
from scripts.swarm.health import focus_check, urgent_hold
from scripts.swarm.probe import ROOT
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger import ledger_priorities, ledger_tasks
from scripts.swarm_ledger.repository import hierarchy
from tests.swarm.test_readiness import doc, snapshot, task
from tests.swarm.test_review_lane import review_ledger as review_ledger
from tests.swarm.test_tick import FakeLedger
from tests.swarm_ledger.test_plan_kind import add
from tests.swarm_ledger.test_task_proof_page import PLAIN, render, texts

pytestmark = pytest.mark.unit

SLAVE, ENGINEER, MASTER = "slave@a1b2c3-0002", "engineer@a1b2c3-0003", "master@a1b2c3-0001"
HELD = "it is held for the slave seat"
CLAIMANT = "^the slave lane holds a task for a slave seat, so only a slave agent claims it$"
NOW = 5_000


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    found = RedisStore(StoreDouble())
    found.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    return found


def both(**fields: Any) -> dict[str, Any]:
    return doc([task("held", lane="slave", **fields), task("free", **fields)])


def write(slug: str, by: str, number: int, **fields: Any) -> tuple[dict[str, Any], list[Any]]:
    op = {"op": "task_update", "id": f"write-{number}", "by": by, "item": "tasks/held", "fields": fields}
    core.check_op(op)
    return core.sync(slug, ops=[op])


def row(state: dict[str, Any]) -> dict[str, Any]:
    return next(found for found in state["tasks"] if found["id"] == "held")


@pytest.mark.feature("swarm-slave-lane-held")
def test_no_worker_lane_is_given_a_held_task_and_the_free_one_is_claimed_as_before(store: RedisStore) -> None:
    view = snapshot(both())
    given = {
        lane: [t["id"] for t in view.rows.values() if readiness.claimable(t, lane, view)] for lane in ("eng", "ci")
    }
    assert given == {"eng": ["free"], "ci": []}
    assert [event.key for event in readiness.offers(view, NOW)] == ["free"]
    _, ready = capacity.ready_work("sw", store, FakeLedger(both()["tasks"]).state("sw"))
    assert [found["id"] for tasks in ready.values() for found in tasks] == ["free"]


@pytest.mark.feature("swarm-slave-lane-held")
def test_the_rank_pass_counts_no_held_task_as_claimable() -> None:
    found = both()
    rows = {t["id"]: t for t in found["tasks"]}
    checks = (lambda _: True, lambda _: True)
    graph = hierarchy.project(found)[0]
    assert dispatcher._claimable(rows, found, graph, "", set(), checks, "sw") == {"free"}


@pytest.mark.feature("swarm-slave-lane-held")
def test_an_offer_queued_before_the_hold_is_never_taken() -> None:
    queue = memory.open_bus(BusConfig(), clock=lambda: NOW).queue(readiness.queue_name("sw", "eng"), QueuePolicy())
    before = snapshot(doc([task("held")]))
    queue.offer(readiness.offer(before.rows["held"], before, NOW))
    assert readiness.take(queue, snapshot(doc([task("held", lane="slave")])), 0) is None


@pytest.mark.feature("swarm-slave-lane-held")
def test_a_held_task_of_the_root_hive_keeps_no_root_slot() -> None:
    assert readiness.root_waiting(snapshot(both(hive=ROOT)), list) == ["free"]


@pytest.mark.feature("swarm-slave-lane-held")
def test_the_claim_verdict_names_the_hold() -> None:
    seen = focus_check.view(both(), "", "sw")
    assert {name: focus_check.verdict(found, seen) for name, found in seen.rows.items()} == {
        "held": HELD,
        "free": focus_check.CLAIMABLE,
    }


@pytest.mark.feature("swarm-slave-lane-held")
def test_an_urgent_held_task_is_no_urgent_hold(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import status

    monkeypatch.setattr(status, "readable_hives", lambda _: ([], {}))
    assert list(urgent_hold.observe(store, "sw", both(rank="urgent"), 0)) == ["free"]


@pytest.mark.feature("swarm-slave-lane-held")
def test_a_held_task_raises_no_priority_and_a_blocked_one_still_does(review_ledger: str) -> None:
    add(review_ledger, "held", lane="slave", kind="ops")
    add(review_ledger, "stuck")
    op = {"op": "task_update", "id": "stuck", "by": MASTER, "item": "tasks/stuck", "fields": {"state": "blocked"}}
    state, rejected = core.sync(review_ledger, ops=[op])
    assert rejected == []
    assert list(ledger_priorities.wanted(state)) == ["tasks/stuck"]


@pytest.mark.feature("swarm-slave-lane-held")
@pytest.mark.parametrize("claimant", [ENGINEER, MASTER, "planner"])
def test_the_ledger_never_gives_a_held_task_to_another_agent(review_ledger: str, claimant: str) -> None:
    add(review_ledger, "held", lane="slave", kind="ops")
    with pytest.raises(ValueError, match=CLAIMANT):
        write(review_ledger, claimant, 1, state="claimed", claimed_by=claimant)
    assert row(core.sync(review_ledger)[0])["claimed_by"] == ""


@pytest.mark.feature("swarm-slave-lane-held")
def test_a_task_an_engineer_holds_moves_to_the_slave_lane_only_once_released(review_ledger: str) -> None:
    add(review_ledger, "held", kind="ops")
    write(review_ledger, ENGINEER, 1, state="claimed", claimed_by=ENGINEER)
    with pytest.raises(ValueError, match=CLAIMANT):
        write(review_ledger, MASTER, 2, lane="slave")
    state, rejected = write(review_ledger, MASTER, 3, lane="slave", state="open", claimed_by="")
    assert (rejected, row(state)["lane"], row(state)["state"]) == ([], "slave", "open")


@pytest.mark.feature("swarm-slave-lane-held")
def test_no_worker_lifts_the_hold_and_a_master_does(review_ledger: str) -> None:
    add(review_ledger, "held", lane="slave", kind="ops")
    state, _ = write(review_ledger, ENGINEER, 1, lane="eng")
    assert "cannot set a task lane" in state["_meta"]["warnings"][0]
    assert row(state)["lane"] == "slave"
    state, rejected = write(review_ledger, MASTER, 2, lane="eng")
    assert (rejected, row(state)["lane"]) == ([], "eng")
    with pytest.raises(ValueError, match="^lane must be one of"):
        write(review_ledger, MASTER, 3, lane="unknown")


@pytest.mark.feature("swarm-slave-lane-held")
def test_the_slave_seat_takes_and_closes_a_held_task(review_ledger: str) -> None:
    add(review_ledger, "held", lane="slave", kind="ops")
    state, rejected = write(review_ledger, SLAVE, 1, state="claimed", claimed_by=SLAVE)
    assert (rejected, row(state)["claimed_by"]) == ([], SLAVE)
    proof = {"command": "kubectl get pod", "output": "the commit"}
    state, rejected = write(review_ledger, SLAVE, 2, state="done", proof=proof)
    assert (rejected, row(state)["state"], row(state)["done"]) == ([], "done", True)


@pytest.mark.feature("swarm-slave-lane-held")
def test_a_seeded_held_task_keeps_the_same_rule() -> None:
    ledger_tasks.check_task({"id": "held", "lane": "slave", "claimed_by": SLAVE})
    with pytest.raises(ValueError, match=CLAIMANT):
        ledger_tasks.check_task({"id": "held", "lane": "slave", "claimed_by": ENGINEER})


@pytest.mark.feature("swarm-slave-lane-held")
def test_the_task_command_takes_the_slave_lane() -> None:
    from scripts.swarm_ledger import ledger

    argv = ["--slug", "demo", "--as", MASTER, "task", "add", "held", "Held", "--lane", "slave"]
    assert ledger.build_parser().parse_args(argv).lane == "slave"


@pytest.mark.feature("swarm-slave-lane-held")
@pytest.mark.parametrize("fault", ["", "claimable", "any claimant"])
def test_the_fresh_session_check_needs_the_claim_and_the_ledger_to_hold_the_task(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    def always(*_: Any, **__: Any) -> bool:
        return True

    if fault == "claimable":
        monkeypatch.setattr(readiness, "ready", always)
    elif fault == "any claimant":
        monkeypatch.setattr(ledger_tasks, "check_lane", always)
    assert fresh_proof.CHECKS["slave-lane-held"]() is not bool(fault)


@pytest.mark.feature("swarm-slave-lane-held")
def test_the_ledger_page_shows_the_seat_a_task_is_held_for() -> None:
    assert "slave" in texts(render({**PLAIN, "lane": "slave"})["tree"])
