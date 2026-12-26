"""A refused launch is recorded the same in memory, by the double, and on NATS records, by the step."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts.swarm import launch_endings
from scripts.swarm.store import RedisStore
from tests.events.nats_server import running
from tests.inbox.records_backend import opened


@pytest.fixture(params=["memory", "records"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[RedisStore]:
    from tests.store_double import StoreDouble

    if request.param == "memory":
        yield RedisStore(StoreDouble())
        return
    with running(tmp_path / "nats") as url, opened(url, "endings") as records:
        yield RedisStore(records)


@pytest.mark.feature("launch-endings-on-records")
@pytest.mark.parametrize(
    ("before", "diagnostic"),
    [(None, True), ({"diagnostic": True}, True), ({"diagnostic": False}, False), ({"reason": "ended"}, False)],
)
def test_a_refusal_stays_diagnostic_until_a_real_ending_is_recorded(
    store: RedisStore, before: dict[str, object] | None, diagnostic: bool
) -> None:
    key = store.key("sw", launch_endings.ENDINGS)
    if before is not None:
        store.redis.hset(key, "e1", json.dumps(before))
    launch_endings.record_refusal(store, "sw", "e1", "no röom", 3)
    assert json.loads(store.redis.hget(key, "e1")) == {"reason": "no röom", "generation": 3, "diagnostic": diagnostic}
    assert launch_endings.terminal(store, "sw", "e1") is not diagnostic
    assert not launch_endings.terminal(store, "sw", "unknown")
