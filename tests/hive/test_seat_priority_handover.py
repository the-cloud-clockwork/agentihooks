import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hooks.lifecycle import gitstate
from scripts import seat_priority
from scripts.hive import reports
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble


@pytest.mark.feature("seat-priority-one-order")
def test_handover_requires_clean_pushed_work_on_the_owning_hive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gitstate, "inspect", lambda *_: SimpleNamespace(dirty=(), unpushed=False, busy=""))
    assert seat_priority.local_work(tmp_path, "engineer@abc-0001", 1000) is None
    own = tmp_path / "agentihooks" / "engineer-abc-0001"
    own.mkdir(parents=True)
    assert seat_priority.local_work(tmp_path, "engineer@abc-0001", 1000) is True
    monkeypatch.setattr(gitstate, "inspect", lambda *_: SimpleNamespace(dirty=("work",), unpushed=False, busy=""))
    assert seat_priority.local_work(tmp_path, "engineer@abc-0001", 1000) is False
    monkeypatch.setattr(gitstate, "inspect", lambda *_: None)
    assert seat_priority.local_work(tmp_path, "engineer@abc-0001", 1000) is None


@pytest.mark.feature("seat-priority-one-order")
@pytest.mark.parametrize("age, pushed, generation", [(0, True, 1), (60_001, True, 1), (0, False, 1), (0, True, 2)])
def test_admission_discovers_only_fresh_safe_matching_execution_candidates(
    age: int, pushed: bool, generation: int
) -> None:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("proof", "agentihooks", 4, 4))
    worker = AgentRecord(
        store.next_name("proof", "eng"), "eng", "task", hive="one", seat="eng-1@proof", state="working"
    )
    worker = store.start_execution("proof", worker)
    seconds, micros = store.redis.time()
    now = seconds * 1000 + micros // 1000
    store.redis.set(
        reports.key("one"),
        json.dumps(
            {
                "observed_at": now - age,
                "executions": {
                    worker.execution_id: {
                        "name": worker.name,
                        "generation": generation,
                        "priority": {"state": "waiting", "since": 10, "pushed": pushed},
                    }
                },
            }
        ),
    )
    decision = seat_priority.decide(
        store.redis,
        seat_priority.Request("proof", "expert-seat", "expert", hive="one"),
        seat_priority.Resource("hive:one", 1, 1),
        now_ms=now,
    )
    assert (decision.handover is not None) == (age == 0 and pushed and generation == 1)
    from unittest.mock import patch

    from scripts.hive import admission
    from scripts.swarm import lease

    with patch.object(lease, "now_ms", return_value=now):
        requested = seat_priority.Request("proof", "second-expert", "expert", hive="one")
        admission.reserve(store.redis, "one", "proof/second-expert", 0, request=requested)
    rows = [json.loads(raw) for raw in store.redis.hgetall(seat_priority.WAITS).values()]
    queued = [row for row in rows if row["name"] == "second-expert"]
    assert bool(queued[0].get("delivery", {}).get("handover")) == (age == 0 and pushed and generation == 1)


@pytest.mark.feature("seat-priority-one-order")
def test_priority_notifications_are_queued_until_delivery_and_sent_once(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = StoreDouble()
    request = seat_priority.Request("proof", "expert-seat", "expert", hive="one")
    resource = seat_priority.Resource("hive:one", 1, 1, detail="physical hive cap")
    sent = []
    monkeypatch.setattr(seat_priority, "tell", lambda *args: sent.append(args))
    seat_priority.decide(redis, request, resource, now_ms=1_000)
    seat_priority.decide(redis, request, resource, now_ms=121_000)
    seat_priority.flush(redis)
    seat_priority.flush(redis)
    assert len(sent) == 1
    assert sent[0][2].overdue
    assert sent[0][2].reason == "physical hive cap"
