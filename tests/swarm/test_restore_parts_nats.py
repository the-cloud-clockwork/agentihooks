"""A snapshot that does not fit one step on NATS records goes back in parts; on Redis it stays one transaction."""

import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from scripts.swarm import fencing, restore_parts
from scripts.swarm import store as store_module
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from tests.events.nats_server import running
from tests.inbox.records_backend import opened
from tests.swarm.test_snapshot import catalog as catalog
from tests.swarm.test_snapshot import everything, seed

MANY = 1_300
Saved = tuple[dict[str, Any], dict[str, Any]]


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("restore") / "nats") as found:
        yield found


@pytest.fixture
def records(url: str, request: pytest.FixtureRequest) -> Iterator[RedisStore]:
    with opened(url, f"restore-{abs(hash(request.node.name))}") as client:
        yield RedisStore(client)


@pytest.fixture(params=["redis", "records"])
def store(request: pytest.FixtureRequest) -> RedisStore:
    import fakeredis

    if request.param == "redis":
        return RedisStore(fakeredis.FakeRedis(decode_responses=True))
    return request.getfixturevalue("records")


@pytest.fixture
def saved() -> Saved:
    """An exported swarm with many keys, and all its Redis held."""
    import fakeredis

    source = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    seed(source, "sw")
    source.redis.mset({source.key("sw", "filler", str(number)): number for number in range(MANY)})
    fencing.read(source, "sw")
    held = everything(source.redis)
    return json.loads(json.dumps(source.export("sw"))), held


def _fail(*_: Any) -> None:
    raise ConnectionError("the store went away")


def end_part_way(store: RedisStore, state: dict[str, Any], source: str = "/old.json") -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(fencing, "replace", _fail)
        with pytest.raises(ConnectionError):
            store.restore("sw", state, source)


@pytest.mark.feature("swarm-restore-in-parts")
def test_a_swarm_over_one_steps_limit_is_restored_whole_and_again_over_itself(store: RedisStore, saved: Saved) -> None:
    state, held = saved
    assert len(state["keys"]) > MANY
    for _ in range(2):
        store.redis.set(store.key("sw", "left-over"), "1")
        store.restore("sw", state)
        assert everything(store.redis) == held
        assert store.redis.pttl(store.key("sw", "claim", "t1")) > 0
    assert store.slugs() == ["sw"]


@pytest.mark.feature("swarm-restore-in-parts")
def test_a_redis_restore_that_fails_leaves_the_old_swarm_as_it_was(
    monkeypatch: pytest.MonkeyPatch, saved: Saved
) -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    before = everything(store.redis)
    monkeypatch.setitem(store_module._WRITE, "list", _fail)
    with pytest.raises(ConnectionError):
        store.restore("sw", saved[0])
    assert everything(store.redis) == before


@pytest.mark.feature("swarm-restore-in-parts")
def test_a_new_swarm_left_half_restored_is_not_listed_and_only_a_restore_goes_on(
    records: RedisStore, saved: Saved
) -> None:
    state, held = saved
    end_part_way(records, state)
    assert records.slugs() == []
    message = "ended part way; run agentihooks swarm sw restore --from /old.json again"
    with pytest.raises(SwarmError, match=message):
        records.create(SwarmConfig("sw", "/repo", 1, 1))
    with pytest.raises(SwarmError, match=message):
        restore_parts.check(records, "sw")
    records.restore("sw", state)
    assert everything(records.redis) == held
    restore_parts.check(records, "sw")


@pytest.mark.feature("swarm-restore-in-parts")
def test_an_old_swarm_left_half_restored_stays_listed_and_paused_and_is_not_exported(
    records: RedisStore, saved: Saved
) -> None:
    records.create(SwarmConfig("sw", "/repo", 1, 1))
    records.update("sw", state="running")
    records.redis.set(records.key("sw", "left-over"), "1")
    end_part_way(records, saved[0], "")
    assert records.slugs() == ["sw"]
    assert records.config("sw").state == "paused"
    assert records.redis.get(records.key("sw", "left-over")) == "1"
    with pytest.raises(SwarmError, match="run agentihooks swarm sw restore again"):
        records.export("sw")


@pytest.mark.feature("swarm-restore-in-parts")
def test_a_half_restored_swarm_can_be_removed(records: RedisStore, saved: Saved) -> None:
    end_part_way(records, saved[0])
    for agent in records.agents("sw"):
        records.drop_agent("sw", agent.name)
    records.remove("sw")
    assert restore_parts.refusal(records, "sw") == ""
    records.create(SwarmConfig("sw", "/repo", 1, 1))
    assert records.slugs() == ["sw"]


@pytest.mark.feature("swarm-restore-in-parts")
def test_nothing_else_touches_a_swarm_while_its_restore_runs(
    records: RedisStore, saved: Saved, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, held = saved
    refused, replace = list[str](), fencing.replace
    others: list[Callable[[], object]] = [
        lambda: records.restore("sw", state),
        lambda: records.create(SwarmConfig("sw", "/repo", 1, 1)),
        lambda: records.remove("sw"),
    ]

    def meanwhile(*args: Any) -> None:
        for other in others:
            with pytest.raises(SwarmError) as raised:
                other()
            refused.append(str(raised.value))
        replace(*args)

    monkeypatch.setattr(fencing, "replace", meanwhile)
    records.restore("sw", state)
    assert refused == ["a restore of swarm sw is running; wait until it ends"] * 3
    assert everything(records.redis) == held


@pytest.mark.feature("swarm-restore-in-parts")
@pytest.mark.parametrize("change", ["config", "type"])
def test_a_snapshot_that_cannot_be_written_whole_changes_nothing(
    records: RedisStore, saved: Saved, change: str
) -> None:
    state = saved[0]
    if change == "config":
        del state["keys"][records.key("sw", "config")]
    else:
        state["keys"][records.key("sw", "filler", "1")]["type"] = "stream"
    with pytest.raises(SwarmError, match="holds no config or a key of an unknown type"):
        records.restore("sw", state)
    assert everything(records.redis) == {}


def enlarge(store: RedisStore, count: int = 1_100) -> dict[str, Any]:
    """Keeps the swarm's fencing as single records and gives it count executions and one fence."""
    fencing.migrate_records(store, "sw", writers_upgraded=True)
    rows = {
        f"e{n}": {"execution_id": f"e{n}", "name": f"n{n}", "seat": f"s{n}", "generation": n, "state": "ended"}
        for n in range(count)
    }

    def add(doc: dict[str, Any]) -> None:
        doc["executions"].update(rows)
        doc["fences"]["old"] = 1

    fencing.write(store, "sw", add)
    return rows


@pytest.mark.feature("swarm-restore-in-parts")
def test_a_large_fencing_document_is_replaced_in_pages(records: RedisStore, saved: Saved) -> None:
    state = saved[0]
    kept = dict(list(enlarge(records).items())[:450])
    state["fencing"] = {**state["fencing"], "executions": kept, "fences": {"new": 2}, "epoch": 9}
    records.restore("sw", state)
    found = fencing.read(records, "sw")
    assert (found["executions"], found["fences"], found["epoch"]) == (kept, {"new": 2}, 9)
    assert set(fencing.records(records, "sw").sections("sw", (fencing.BY_NAME,))[fencing.BY_NAME]) == {
        f"n{n}" for n in range(450)
    }


@pytest.mark.feature("swarm-restore-in-parts")
def test_a_fenced_row_changed_between_two_pages_is_replaced_all_the_same(records: RedisStore) -> None:
    rows, pages = enlarge(records), list[int]()

    def between() -> None:
        pages.append(1)
        if len(pages) == 2:
            fencing.write(records, "sw", lambda doc: doc["fences"].update(old=2))

    fencing.replace(records, "sw", {"executions": {"e1": rows["e1"]}, "fences": {}, "epoch": 9}, between)
    found = fencing.read(records, "sw")
    assert (found["executions"], found["fences"], found["epoch"]) == ({"e1": rows["e1"]}, {}, 9)


@pytest.mark.feature("swarm-restore-in-parts")
def test_a_fenced_row_that_changes_before_every_page_ends_the_restore(records: RedisStore) -> None:
    enlarge(records, 2)
    pages: list[int] = []

    def between() -> None:
        pages.append(1)
        fencing.write(records, "sw", lambda doc: doc["fences"].update(old=len(pages) + 1))

    with pytest.raises(SwarmError, match="the swarm fencing state kept changing"):
        fencing.replace(records, "sw", {"executions": {}, "fences": {}}, between)
    assert len(pages) == fencing.ATTEMPTS
    assert fencing.read(records, "sw")["fences"] == {"old": fencing.ATTEMPTS + 1}
