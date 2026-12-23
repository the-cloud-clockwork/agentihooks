"""The rank applier rejects a rank pass whose authorizing inputs changed since it was computed, and a rank pass whose
worker job fails, times out or replies oversize ends failed with no write taken."""

import json
import os
from typing import Any

import pytest

from scripts.swarm import dispatcher, timing
from scripts.swarm.store import RedisStore
from scripts.tick import cpu_worker, engine
from scripts.tick.deadline import Deadline
from scripts.tick.ports.records import RevisionConflict
from scripts.tick.step import Context, Domain, Write
from scripts.tick.steps import PASS, RAISED, place, tasks
from tests.tick import test_rank_characterisation as pinned

pytestmark = pytest.mark.unit

store = pinned.store


def _decided(found: RedisStore) -> dispatcher.Ranking:
    config = found.config(pinned.SLUG)
    return pinned.decide(pinned.SLUG, config, found, pinned.Ledger(), pinned.doc(pinned.ladder()), 1)


def _write(ranking: dispatcher.Ranking) -> Write:
    return Write(tasks.RANK, pinned.SLUG, ranking, expected=ranking.head)


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_a_rank_pass_lands_while_its_heads_and_authorizing_inputs_hold(store: RedisStore) -> None:
    store.update(pinned.SLUG, autonomy="delegate", max_eng=2)
    found = tasks.rank_writer(store)(_write(_decided(store)))
    assert [line.split(":")[0] for line in found if "claim queue" in line] == [
        "put task a at the head of the eng claim queue",
        "put task b at the head of the eng claim queue",
    ]
    assert json.loads(store.redis.get(store.key(pinned.SLUG, pinned.HEAD)))["eng"] == ["a", "b"]


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize(
    "changed",
    [{"autonomy": "assist"}, {"max_eng": 3}, {"focus_weight": 25}],
)
def test_a_rank_pass_whose_autonomy_focus_or_seats_changed_is_dropped_with_no_write(
    store: RedisStore, changed: dict[str, Any]
) -> None:
    store.update(pinned.SLUG, autonomy="delegate", max_eng=2, focus_weight=50)
    ranking = _decided(store)
    store.update(pinned.SLUG, **changed)
    with pytest.raises(RevisionConflict, match="changed since the rank pass read them"):
        tasks.rank_writer(store)(_write(ranking))
    assert store.redis.get(store.key(pinned.SLUG, pinned.HEAD)) is None


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_a_rank_pass_whose_capacity_decision_moved_its_seats_is_dropped_with_no_write(store: RedisStore) -> None:
    store.update(pinned.SLUG, autonomy="delegate", max_eng=2)
    ranking = _decided(store)
    decision = {"effective": {"eng": 1, "ci": 0, "plan": 0, "review": 0}, "autoscale": {}}
    store.redis.set(store.key(pinned.SLUG, "quota-capacity"), json.dumps(decision))
    with pytest.raises(RevisionConflict, match="lane seats"):
        tasks.rank_writer(store)(_write(ranking))
    assert store.redis.get(store.key(pinned.SLUG, pinned.HEAD)) is None


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_a_rank_pass_whose_saved_heads_moved_is_dropped_with_no_write(store: RedisStore) -> None:
    store.update(pinned.SLUG, autonomy="delegate", max_eng=2)
    ranking = _decided(store)
    store.redis.set(store.key(pinned.SLUG, pinned.HEAD), json.dumps({"eng": ["z"]}))
    with pytest.raises(RevisionConflict, match="claim queue heads"):
        tasks.rank_writer(store)(_write(ranking))
    assert store.redis.get(store.key(pinned.SLUG, pinned.HEAD)) == json.dumps({"eng": ["z"]})


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_a_proposing_rank_pass_lands_its_proposals_whatever_the_seats_since(store: RedisStore) -> None:
    store.update(pinned.SLUG, autonomy="assist")
    config = store.config(pinned.SLUG)
    ranking = pinned.decide(pinned.SLUG, config, store, pinned.Ledger(), pinned.operator_ranked(), 1)
    store.update(pinned.SLUG, max_eng=4)
    found = tasks.rank_writer(store)(_write(ranking))
    assert [line.split(":")[0] for line in found if line.startswith("proposed")] == [
        "proposed rank high for task c to the master"
    ]


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_a_rank_pass_still_lands_after_a_task_row_changed_and_the_next_pass_reads_the_fresh_rows(
    store: RedisStore,
) -> None:
    store.update(pinned.SLUG, autonomy="delegate", max_eng=2)
    rows = pinned.ladder()
    ranking = pinned.decide(pinned.SLUG, store.config(pinned.SLUG), store, pinned.Ledger(), pinned.doc(rows), 1)
    rows[0]["state"] = "done"
    found = tasks.rank_writer(store)(_write(ranking))
    assert [line.split(":")[0] for line in found if "claim queue" in line] == [
        "put task a at the head of the eng claim queue",
        "put task b at the head of the eng claim queue",
    ]
    fresh = pinned.decide(pinned.SLUG, store.config(pinned.SLUG), store, pinned.Ledger(), pinned.doc(rows), 2)
    assert fresh.landed is not None and "a" not in fresh.landed["eng"]


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_the_rank_step_records_the_child_pid_and_cpu_of_its_worker_job(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    store.update(pinned.SLUG, autonomy="delegate", max_eng=2)
    state = {
        "slug": pinned.SLUG,
        "config": store.config(pinned.SLUG),
        "store": store,
        "ledger": pinned.Ledger(),
        "doc": pinned.doc(pinned.ladder()),
        "now_ms": 1,
    }
    tick = type("Tick", (), {"dispatcher": dispatcher})
    with timing.tick(pinned.SLUG):
        (write,) = tasks.rank_writes(tick, state.__getitem__, Deadline.after(60.0))
    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    (worker,) = [row for row in rows if row.get("step") == tasks.RANK_WORKER and row["phase"] == "finished"]
    assert worker["worker_pid"] not in (None, os.getpid())
    assert worker["worker_cpu_s"] >= 0.0
    assert getattr(getattr(write, "value", None), "landed", None) is not None


class _State:
    def __init__(self, state: dict[str, object]) -> None:
        self.state = state

    def read(self, domain: Domain, key: str) -> object | None:
        return self.state.get(key) if domain == PASS else None


class _Failing:
    def __init__(self, error: cpu_worker.WorkerError) -> None:
        self.error = error
        self.runs = 0

    def run(self, name: str, payload: Any, deadline: Deadline) -> cpu_worker.Reply:
        self.runs += 1
        raise self.error


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize(
    "error",
    [
        cpu_worker.WorkerError("job failed in the worker"),
        cpu_worker.WorkerTimeout("no reply"),
        cpu_worker.Oversize("reply over the limit"),
        cpu_worker.Expired("waited past its deadline"),
    ],
)
def test_a_rank_pass_whose_worker_job_fails_holds_the_failure_and_takes_no_write(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, error: cpu_worker.WorkerError
) -> None:
    store.update(pinned.SLUG, autonomy="delegate", max_eng=2)
    failing = _Failing(error)
    monkeypatch.setattr(cpu_worker, "WORKER", failing)
    taken: list[Write] = []
    state = {
        "slug": pinned.SLUG,
        "config": store.config(pinned.SLUG),
        "store": store,
        "ledger": pinned.Ledger(),
        "doc": pinned.doc(pinned.ladder()),
        "now_ms": 1,
        "box": {},
    }
    step = next(step for step in place.STEPS if step.name == "rank pass")
    ctx = Context(_State(state), Deadline.after(30.0))
    (record,) = engine.run_group(place.PLACEMENT, ctx, [step], apply={tasks.RANK: taken.append})
    assert failing.runs == 1
    assert record.outcome == engine.OK
    assert state["box"][RAISED] is error
    assert taken == []
    assert store.redis.get(store.key(pinned.SLUG, pinned.HEAD)) is None
