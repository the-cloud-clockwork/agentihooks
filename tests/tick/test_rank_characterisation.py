"""The rank decision's heads, steps and actions on recorded inputs, pinned before its computation moves to a worker."""

import json
from typing import Any

import pytest

from scripts.gates import log as gate_log
from scripts.swarm import dispatcher, metrics
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
NOW = 1_800_000_000_000
HEAD = "dispatch-head"


def task(task_id: str, phase: str = "p1", **fields: Any) -> dict[str, Any]:
    return {"id": task_id, "title": f"title {task_id}", "phase": phase, "state": "open", "lane": "eng", **fields}


def ladder() -> list[dict[str, Any]]:
    return [
        task("a"),
        task("b"),
        task("c"),
        task("x", depends_on=["a", "b"]),
        task("y", depends_on=["a"]),
        task("z", depends_on=["a", "b", "c"]),
    ]


def doc(tasks: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"overview": "o", "tasks": tasks, "phases": [{"id": "p1", "depends_on": []}], **extra}


def operator_ranked() -> dict[str, Any]:
    tasks = ladder()
    tasks[0]["rank"], tasks[1]["rank"] = "low", "normal"
    return doc(tasks, _meta={"stamps": {"tasks/a/rank": {"by": "operator"}, "tasks/b/rank": {"by": "operator"}}})


class Ledger:
    def __init__(self) -> None:
        self.comments: list[tuple[str, str, str]] = []

    def comment(self, slug: str, task_id: str, text: str, by: str) -> None:
        self.comments.append((task_id, text, by))


@pytest.fixture
def store(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    import fakeredis

    monkeypatch.setattr(gate_log, "swarm_home", lambda: tmp_path)
    monkeypatch.setattr(metrics, "record", lambda table, found, now_ms: [])
    saved = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    saved.create(SwarmConfig(SLUG, "/repo", max_eng=0, max_ci=0))
    return saved


def decide(slug: str, config: Any, store: Any, ledger: Any, doc: dict[str, Any], now_ms: int) -> dispatcher.Ranking:
    """Decide the rank pass in this process: gather, plan and build, as the tick's worker path does across its child."""
    found = dispatcher.rank_gather(slug, config, store, doc, now_ms)
    return dispatcher.rank_build(store, ledger, found, dispatcher.rank_plan(found))


def taken(ranking: dispatcher.Ranking) -> list[str]:
    return [action.text for step in ranking.steps if (action := step())]


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_a_delegated_rank_decision_puts_the_leading_tasks_at_the_head_of_their_lane(store: RedisStore) -> None:
    store.update(SLUG, autonomy="delegate", max_eng=2)
    ledger = Ledger()
    decided = decide(SLUG, store.config(SLUG), store, ledger, doc(ladder()), NOW)
    assert (decided.at_ms, decided.head) == (NOW, None)
    assert decided.landed is not None and not any(decided.landed.values())
    actions = taken(decided)
    assert [action.split(":")[0] for action in actions] == [
        "put task a at the head of the eng claim queue",
        "put task b at the head of the eng claim queue",
    ]
    assert decided.landed["eng"] == ["a", "b"]
    assert [comment[0] for comment in ledger.comments] == ["a", "b"]


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_a_delegated_rank_decision_takes_a_left_head_off_its_lane_before_it_enters_the_new_one(
    store: RedisStore,
) -> None:
    store.update(SLUG, autonomy="delegate", max_eng=1)
    store.redis.set(store.key(SLUG, HEAD), json.dumps({"eng": ["c"]}))
    decided = decide(SLUG, store.config(SLUG), store, Ledger(), doc(ladder()), NOW)
    assert decided.head == json.dumps({"eng": ["c"]})
    actions = taken(decided)
    assert [action.split(":")[0] for action in actions] == [
        "moved task c out of the head of the eng claim queue",
        "put task a at the head of the eng claim queue",
    ]
    assert decided.landed is not None and decided.landed["eng"] == ["a"]


@pytest.mark.feature("rank-compute-on-a-bounded-cpu-worker")
def test_a_proposing_rank_decision_proposes_only_tasks_the_operator_did_not_rank(store: RedisStore) -> None:
    store.update(SLUG, autonomy="assist")
    decided = decide(SLUG, store.config(SLUG), store, Ledger(), operator_ranked(), NOW)
    assert (decided.head, decided.landed) == (None, None)
    actions = taken(decided)
    assert [action.split(":")[0] for action in actions] == ["proposed rank high for task c to the master"]
