"""A swarm of more keys than one step holds is restored in parts, on Redis and on NATS records, and a restore that ended
part way runs again."""

import json
from collections.abc import Iterator
from typing import Any

import pytest

from scripts.swarm import fencing
from scripts.swarm import store as store_module
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from tests.events.nats_server import running
from tests.inbox.records_backend import opened
from tests.swarm.test_snapshot import catalog as catalog
from tests.swarm.test_snapshot import everything, seed

MANY = 1_300


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("restore") / "nats") as found:
        yield found


@pytest.fixture(params=["redis", "records"])
def store(request: pytest.FixtureRequest) -> Iterator[RedisStore]:
    import fakeredis

    if request.param == "redis":
        yield RedisStore(fakeredis.FakeRedis(decode_responses=True))
        return
    with opened(request.getfixturevalue("url"), f"restore-{abs(hash(request.node.name))}") as records:
        yield RedisStore(records)


@pytest.fixture
def saved() -> tuple[dict[str, Any], dict[str, Any]]:
    """An exported swarm with many keys and many members of one shared set, and all its Redis held."""
    import fakeredis

    source = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    seed(source, "sw")
    source.redis.mset({source.key("sw", "filler", str(number)): number for number in range(MANY)})
    fencing.read(source, "sw")
    held = everything(source.redis)
    return json.loads(json.dumps(source.export("sw"))), held


def _fail(*_: Any) -> None:
    raise ConnectionError("the store went away")


@pytest.mark.feature("swarm-restore-in-parts")
def test_a_swarm_over_one_steps_limit_is_restored_whole_and_again_over_itself(
    store: RedisStore, saved: tuple[dict[str, Any], dict[str, Any]]
) -> None:
    state, held = saved
    assert len(state["keys"]) > MANY
    for _ in range(2):
        store.restore("sw", state)
        assert everything(store.redis) == held
        assert store.redis.pttl(store.key("sw", "claim", "t1")) > 0
    assert store.slugs() == ["sw"]


@pytest.mark.feature("swarm-restore-in-parts")
@pytest.mark.parametrize("ends_at", ["keys", "fencing"])
def test_a_restore_that_ended_part_way_is_named_and_runs_again(
    store: RedisStore, saved: tuple[dict[str, Any], dict[str, Any]], ends_at: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, held = saved
    with monkeypatch.context() as patch:
        if ends_at == "keys":
            patch.setitem(store_module._WRITE, "list", _fail)
        else:
            patch.setattr(fencing, "replace", _fail)
        with pytest.raises(ConnectionError):
            store.restore("sw", state)
    assert store.slugs() == []
    with pytest.raises(SwarmError, match="ended part way; run agentihooks swarm sw restore again"):
        store.config("sw")
    with pytest.raises(SwarmError, match="ended part way"):
        store.create(SwarmConfig("sw", "/repo", 1, 1))
    store.restore("sw", state)
    assert everything(store.redis) == held
    assert store.config("sw").slug == "sw"
