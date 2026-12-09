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
    decided = pinned.decide(pinned.SLUG, config, store, pinned.Ledger(), doc, pinned.NOW)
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
    assert [row[4] for row in plan["steps"]] == ["", ""]
    assert plan["landed"]["eng"] == ["c"]


@pytest.mark.feature("rank-plan-reads-no-live-client")
def test_a_proposing_rank_plan_names_each_raise_with_no_lane_or_reason(store: RedisStore) -> None:
    store.update(pinned.SLUG, autonomy="assist")
    found = dispatcher.rank_gather(pinned.SLUG, store.config(pinned.SLUG), store, pinned.doc(pinned.ladder()), 1)
    plan = dispatcher.rank_plan(found)
    assert plan["landed"] is None and plan["steps"]
    assert {(row[0], row[1], row[3]) for row in plan["steps"]} == {(dispatcher.PROPOSES, "", "")}


@pytest.mark.feature("rank-plan-reads-no-live-client")
def test_a_proposing_rank_plan_orders_its_raises_under_the_swarm_focus_weight(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.update(pinned.SLUG, autonomy="assist", focus_weight=80)
    found = dispatcher.rank_gather(pinned.SLUG, store.config(pinned.SLUG), store, pinned.doc(pinned.ladder()), 1)
    weights: list[int] = []

    def ordered(doc: dict[str, Any], named: str, scores: dict[str, Any], caps: Any, weight: int = 50) -> list[str]:
        weights.append(weight)
        return []

    monkeypatch.setattr(dispatcher, "ordered", ordered)
    assert dispatcher.rank_plan(found) == {"landed": None, "steps": []}
    assert weights == [80]


class _Branches:
    def __init__(self, pairs: set[tuple[str, str]]) -> None:
        self.dependency_branches = self
        self.pairs = pairs
        self.naming = "the real naming port"

    def published(self, dependency: dict[str, Any], task: dict[str, Any], slug: str) -> bool:
        return (dependency["id"], task["id"]) in self.pairs


def _stacked() -> dict[str, Any]:
    return pinned.doc(
        [
            pinned.task("a", state="claimed", claimed_by="e"),
            pinned.task("y", depends_on=["a"]),
            pinned.task("w", depends_on=["y"]),
            pinned.task("f", after_release="v1.5.0"),
            pinned.task("g", depends_on=["f"]),
        ]
    )


@pytest.mark.feature("rank-plan-reads-no-live-client")
@pytest.mark.parametrize("pairs", [set(), {("a", "y")}])
@pytest.mark.parametrize("tags", [["v1.4.0"], ["v1.6.0"]])
def test_a_resolved_rank_plan_answers_branches_and_release_floors_from_what_its_parent_gathered(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, pairs: set[tuple[str, str]], tags: list[str]
) -> None:
    from scripts.swarm import release_wait
    from scripts.swarm_ledger import ports

    branches = _Branches(set(pairs))
    monkeypatch.setitem(ports.BOUND, "swarm", branches)
    monkeypatch.setattr(release_wait, "tags", lambda config: list(tags))
    store.update(pinned.SLUG, autonomy="delegate", max_eng=4)
    config = store.config(pinned.SLUG)
    local = dispatcher.rank_plan(dispatcher.rank_gather(pinned.SLUG, config, store, _stacked(), pinned.NOW))
    found = dispatcher.rank_gather(pinned.SLUG, config, store, _stacked(), pinned.NOW, resolved=True)
    assert (found.tags, found.published) == (tags, frozenset(pairs))
    branches.pairs = set()
    monkeypatch.setattr(release_wait, "tags", lambda config: [])
    assert dispatcher.rank_plan(found) == local
    assert ports.BOUND["swarm"] is branches
    entered = {row[2] for row in local["steps"] if row[0] == dispatcher.ENTERS}
    assert ("y" in entered, "f" in entered) == (bool(pairs), tags == ["v1.6.0"])


@pytest.mark.feature("rank-plan-reads-no-live-client")
def test_the_answered_swarm_port_hands_every_other_read_to_the_real_port() -> None:
    real = _Branches(set())
    answered = dispatcher._Answered(frozenset({("a", "y")}), lambda: real)
    assert answered.naming == "the real naming port"
    assert answered.dependency_branches.published({"id": "a"}, {"id": "y"}, "sw")
    assert not answered.dependency_branches.published({"id": "a"}, {"id": "w"}, "sw")


@pytest.mark.feature("rank-plan-reads-no-live-client")
def test_a_resolved_rank_plan_reads_other_swarm_ports_from_the_port_bound_before_it(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import release_wait
    from scripts.swarm_ledger import ports

    branches = _Branches(set())
    monkeypatch.setitem(ports.BOUND, "swarm", branches)
    monkeypatch.setattr(release_wait, "tags", lambda config: [])
    found = dispatcher.rank_gather(pinned.SLUG, store.config(pinned.SLUG), store, _stacked(), pinned.NOW, resolved=True)

    def seen(found: dispatcher.Gathered) -> dict[str, Any]:
        return {"naming": ports.swarm().naming, "bound": ports.swarm() is branches}

    monkeypatch.setattr(dispatcher, "_plan", seen)
    assert dispatcher.rank_plan(found) == {"naming": "the real naming port", "bound": False}
    assert ports.BOUND["swarm"] is branches


@pytest.mark.feature("rank-plan-reads-no-live-client")
def test_a_resolved_rank_plan_leaves_an_unbound_swarm_port_unbound(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import release_wait
    from scripts.swarm_ledger import composition, ports

    branches = _Branches(set())
    monkeypatch.setitem(ports.BOUND, "swarm", branches)
    monkeypatch.setattr(release_wait, "tags", lambda config: [])
    found = dispatcher.rank_gather(pinned.SLUG, store.config(pinned.SLUG), store, _stacked(), pinned.NOW, resolved=True)
    monkeypatch.delitem(ports.BOUND, "swarm")
    monkeypatch.setattr(composition, "adapters", lambda: {"swarm": branches})
    dispatcher.rank_plan(found)
    assert "swarm" not in ports.BOUND
