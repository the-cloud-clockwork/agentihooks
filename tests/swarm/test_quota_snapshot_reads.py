import json
from typing import Any

import pytest

from scripts.swarm import capacity
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit


@pytest.mark.feature("quota-snapshot-batched-reads")
def test_the_launches_of_ready_tasks_take_two_requests_however_many_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    envelope, saved = {"reason": "quota"}, {"harness": "codex"}
    store.redis.set(store.key("sw", "handoff-envelope", "b"), json.dumps(envelope))
    store.redis.hset(store.key("sw", "launch-assignments"), "c", json.dumps(saved))
    asked: list[str] = []
    execute = store.redis.execute_command

    def counted(*args: Any, **options: Any) -> Any:
        asked.append(args[0])
        return execute(*args, **options)

    monkeypatch.setattr(store.redis, "execute_command", counted)
    ready: dict[str, list[dict[str, Any]]] = {
        "eng": [{"id": "a"}, {"id": "b"}],
        "ci": [{"id": "c", "profile": "cicd"}],
        "plan": [],
    }
    assert capacity.with_launches(store, "sw", ready) == {
        "eng": [
            {"id": "a", "handoff_envelope": None, "launch_assignment": {}},
            {"id": "b", "handoff_envelope": envelope, "launch_assignment": {}},
        ],
        "ci": [{"id": "c", "profile": "cicd", "handoff_envelope": None, "launch_assignment": saved}],
        "plan": [],
    }
    assert sorted(asked) == ["HMGET", "MGET"]
    asked.clear()
    assert capacity.with_launches(store, "sw", {"eng": [], "ci": []}) == {"eng": [], "ci": []}
    assert store.handoff_envelopes("sw", []) == {}
    assert asked == []
