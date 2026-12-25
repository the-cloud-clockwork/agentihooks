import json
from collections.abc import Iterator
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hub import slots

pytestmark = pytest.mark.unit
SLUG = "fixture"


@pytest.fixture
def rig() -> Iterator[SimpleNamespace]:
    from scripts.hive import starts
    from scripts.hive.orders import Orders, Start
    from scripts.swarm import lease
    from scripts.swarm.store import RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "agentihooks", 1, 1))
    start = Start(
        SLUG,
        "execution-one",
        3,
        "master",
        "master",
        "master",
        "account",
        "claude",
        "subscription",
        "prompt",
        1,
        lease.now_ms(store) + 60_000,
        "one",
    )
    store.redis.hset(store.key(SLUG, starts.STARTS), start.task, json.dumps(asdict(start)))
    for pod in ("pod-a", "pod-b"):
        store.redis.set(Orders(store.redis).pod("one", pod), "1")
    yield SimpleNamespace(store=store, start=start, orders=Orders(store.redis))
    store.redis.close()


def ask(rig: SimpleNamespace, pod: str, hive: str = "one", **fields: Any) -> Any:
    request = {"op": "claim_start", "hive": hive, "pod": pod, "task": "master", "execution": "execution-one", **fields}
    admitter: Any = SimpleNamespace(store=rig.store)
    bus: Any = None
    answer = json.loads(slots.handle(bus, f"slots.{SLUG}.{hive}", json.dumps(request).encode(), admitter=admitter))
    assert answer["ok"], answer
    return answer["result"]


@pytest.mark.feature("hub-hands-a-placed-start-to-one-pod")
def test_the_first_pod_that_asks_gets_the_start_and_a_second_pod_gets_nothing(rig: SimpleNamespace) -> None:
    assert ask(rig, "pod-a") == asdict(rig.start)
    assert ask(rig, "pod-b") is None


@pytest.mark.feature("hub-hands-a-placed-start-to-one-pod")
def test_a_pod_whose_answer_was_lost_gets_the_same_start_again(rig: SimpleNamespace) -> None:
    assert ask(rig, "pod-a") == ask(rig, "pod-a") == asdict(rig.start)


@pytest.mark.feature("hub-hands-a-placed-start-to-one-pod")
def test_a_row_that_reads_as_no_start_leaves_the_other_starts_to_claim(rig: SimpleNamespace) -> None:
    from scripts.hive import starts

    rig.store.redis.hset(rig.store.key(SLUG, starts.STARTS), "broken", '{"unknown": 1}')
    assert ask(rig, "pod-a") == asdict(rig.start)
    assert ask(rig, "pod-a", task="broken") is None


@pytest.mark.feature("hub-hands-a-placed-start-to-one-pod")
def test_a_start_claimed_by_a_pod_that_is_gone_goes_to_the_next_pod(rig: SimpleNamespace) -> None:
    ask(rig, "pod-a")
    rig.store.redis.delete(rig.orders.pod("one", "pod-a"))
    assert ask(rig, "pod-b") == asdict(rig.start)
    rig.store.redis.set(rig.orders.pod("one", "pod-a"), "1")
    assert ask(rig, "pod-a") is None


@pytest.mark.parametrize(
    "fields", [{"hive": "two"}, {"execution": "execution-two"}, {"task": "other"}], ids=["hive", "execution", "task"]
)
@pytest.mark.feature("hub-hands-a-placed-start-to-one-pod")
def test_a_start_is_given_to_no_other_hive_and_for_no_other_execution(
    rig: SimpleNamespace, fields: dict[str, str]
) -> None:
    assert ask(rig, "pod-a", **fields) is None
    assert ask(rig, "pod-b") == asdict(rig.start)


@pytest.mark.feature("hub-hands-a-placed-start-to-one-pod")
def test_a_start_past_its_deadline_is_given_to_nobody(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import lease

    monkeypatch.setattr(lease, "now_ms", lambda store: rig.start.expires_at)
    assert ask(rig, "pod-a") is None


@pytest.mark.feature("hub-hands-a-placed-start-to-one-pod")
def test_the_claim_of_a_start_ends_with_its_deadline(rig: SimpleNamespace) -> None:
    from scripts.hive import starts

    ask(rig, "pod-a")
    assert 0 < rig.store.redis.pttl(starts.claim_key(rig.store, rig.start)) <= 60_000


@pytest.mark.feature("hub-hands-a-placed-start-to-one-pod")
def test_a_hub_without_a_store_names_the_operation_it_cannot_serve() -> None:
    bus: Any = None
    request = {"op": "claim_start", "hive": "one", "pod": "pod-a", "task": "master", "execution": "execution-one"}
    answer = json.loads(slots.handle(bus, f"slots.{SLUG}.one", json.dumps(request).encode()))
    assert answer == {"ok": False, "error": "unknown slot operation 'claim_start'"}
