"""The rank pass computed in the CPU worker's child decides the same heads, steps and actions as the in process rank
decision on the same inputs, and the child is another process."""

import json
import os
from typing import Any

import pytest

from scripts.swarm import dispatcher
from scripts.swarm.store import RedisStore
from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline
from tests.tick import test_rank_characterisation as pinned

pytestmark = pytest.mark.unit

store = pinned.store


def _plain(found: dispatcher.Ranking) -> list[tuple[Any, ...]]:
    return [
        tuple(arg for arg in getattr(step, "args", ()) if isinstance(arg, (str, dict, tuple))) for step in found.steps
    ]


def _cases() -> list[tuple[str, dict[str, Any], dict[str, Any], str | None]]:
    return [
        ("delegate", {"max_eng": 2}, pinned.doc(pinned.ladder()), None),
        ("delegate", {"max_eng": 1}, pinned.doc(pinned.ladder()), json.dumps({"eng": ["c"]})),
        ("full", {"max_eng": 3, "max_ci": 1}, pinned.operator_ranked(), None),
        ("assist", {}, pinned.operator_ranked(), None),
        ("assist", {}, pinned.doc(pinned.ladder()), None),
    ]


@pytest.mark.feature("rank-plan-reads-no-live-client")
@pytest.mark.parametrize(("autonomy", "caps", "doc", "head"), _cases())
def test_the_worker_rank_pass_decides_what_the_in_process_rank_decision_decides(
    store: RedisStore, autonomy: str, caps: dict[str, int], doc: dict[str, Any], head: str | None
) -> None:
    store.update(pinned.SLUG, autonomy=autonomy, **caps)
    if head is not None:
        store.redis.set(store.key(pinned.SLUG, pinned.HEAD), head)
    config = store.config(pinned.SLUG)
    local = dispatcher.rank_gather(pinned.SLUG, config, store, json.loads(json.dumps(doc)), pinned.NOW)
    found = dispatcher.rank_gather(pinned.SLUG, config, store, json.loads(json.dumps(doc)), pinned.NOW, resolved=True)
    reply = cpu_worker.WORKER.run(cpu_worker.RANK, found, Deadline.after(60.0))
    assert reply.pid != os.getpid()
    assert json.loads(json.dumps(reply.value)) == json.loads(json.dumps(dispatcher.rank_plan(local)))
    remote = dispatcher.rank_build(store, pinned.Ledger(), found, reply.value)
    decided = dispatcher.rank_decision(pinned.SLUG, config, store, pinned.Ledger(), doc, pinned.NOW)
    assert (remote.at_ms, remote.head, remote.inputs, remote.landed) == (
        decided.at_ms,
        decided.head,
        decided.inputs,
        decided.landed,
    )
    assert _plain(remote) == _plain(decided)


@pytest.mark.feature("rank-plan-reads-no-live-client")
def test_the_rank_plan_is_plain_data_naming_each_step_by_kind_lane_task_and_reason(store: RedisStore) -> None:
    store.update(pinned.SLUG, autonomy="delegate", max_eng=1)
    store.redis.set(store.key(pinned.SLUG, pinned.HEAD), json.dumps({"eng": ["c"]}))
    found = dispatcher.rank_gather(pinned.SLUG, store.config(pinned.SLUG), store, pinned.doc(pinned.ladder()), 1)
    plan = dispatcher.rank_plan(found)
    assert [row[:3] for row in plan["steps"]] == [
        (dispatcher.LEAVES, "eng", "c"),
        (dispatcher.ENTERS, "eng", "a"),
    ]
    assert plan["landed"]["eng"] == ["c"]
