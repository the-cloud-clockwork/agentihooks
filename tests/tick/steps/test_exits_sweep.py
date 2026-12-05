from typing import Any

import fakeredis
import pytest

from scripts.hive import scope
from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import observe


@pytest.mark.feature("exits-sweep-batch-home")
def test_exits_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scope, "member", lambda: "")
    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    gone, live = (store.next_name("sw", "eng") for _ in range(2))
    seat = "eng-1@sw"
    store.seats.occupy(seat, gone, 1)
    item = inbox.send("sender", gone, "keep this work")
    store.put_agent("sw", AgentRecord(live, "eng", "t1", seat=seat))
    store.seats.occupy(seat, live, 2)
    ledger = object()
    reads = []
    agents = RedisStore.agents

    def counted(client: RedisStore, slug: str) -> list[AgentRecord]:
        reads.append(slug)
        return agents(client, slug)

    def tasks(source: object, slug: str) -> dict[str, Any]:
        assert source is ledger
        assert slug == "sw"
        return {"tasks": [{"id": "t1", "claimed_by": gone, "state": "claimed"}]}

    monkeypatch.setattr(RedisStore, "agents", counted)
    monkeypatch.setattr(observe.tick, "pass_state", tasks)
    step = next(step for step in observe.STEPS if step.name == "exits sweep")
    assert step.feature == "exits-sweep-batch-home"
    assert observe.step_exits_sweep("sw", store, ledger) == []
    assert reads == ["sw"]
    assert inbox.get(item.id).address == seat
    assert inbox.get(item.id).state == "pending"
