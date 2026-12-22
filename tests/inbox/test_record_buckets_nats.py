"""The login keys in a bucket of their own, beside the one of the swarm's other keys, through one client."""

from collections.abc import Iterator
from typing import Any

import pytest
from redis.exceptions import ResponseError, WatchError

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.events.record_names import LOGIN_ROOT
from scripts.inbox.record_client import GATE, ON_RECORDS, Script, StoreClient, step
from scripts.inbox.record_store import Answering, Commands
from scripts.swarm.keyspace import ROOT
from tests.events.nats_server import running

pytestmark = pytest.mark.xdist_group("nats-inbox")
LOGIN, SEAT = f"{LOGIN_ROOT}:member:m1", f"{ROOT}:seat:a"


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("buckets") / "nats") as found:
        yield found


@pytest.fixture
def records(url: str, request: pytest.FixtureRequest) -> Iterator[Answering]:
    bus = open_bus(BusConfig(backend="nats", url=url))
    name = f"{abs(hash(request.node.name))}"
    found = Answering(bus, f"swarm-{name}", f"logins-{name}")
    found.provision()
    found.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    yield found
    bus.close()


@pytest.fixture
def client(records: Answering) -> StoreClient:
    return StoreClient(None, lambda: records)


@pytest.mark.feature("swarm-record-buckets")
def test_a_key_is_stored_in_the_bucket_its_prefix_names(client: StoreClient, records: Answering) -> None:
    client.hset(LOGIN, mapping={"token": "x"})
    client.set(SEAT, "eng")
    assert records.logins.names() == [f"k.{LOGIN_ROOT}.member.m1"]
    assert sorted(records.names()) == [GATE, f"k.{ROOT}.seat.a"]
    assert (client.hgetall(LOGIN), client.get(SEAT)) == ({"token": "x"}, "eng")


@pytest.mark.feature("swarm-record-buckets")
def test_a_listing_reads_the_buckets_its_pattern_can_match(client: StoreClient) -> None:
    client.set(LOGIN, "1")
    client.set(SEAT, "2")
    assert sorted(client.keys()) == sorted(client.scan_iter(f"{ROOT}*")) == sorted([LOGIN, SEAT])
    assert client.keys(f"{LOGIN_ROOT}:*") == client.keys(LOGIN) == [LOGIN]
    assert client.keys(f"{ROOT}:*") == [SEAT]


@pytest.mark.feature("swarm-record-buckets")
def test_a_batch_without_a_transaction_is_run_for_each_bucket_and_answers_in_order(client: StoreClient) -> None:
    with client.pipeline(transaction=False) as pipe:
        for number in range(3):
            pipe.set(f"{LOGIN}:{number}", number)
            pipe.incr(SEAT)
        assert pipe.execute() == [True, 1, True, 2, True, 3]
    with client.pipeline(transaction=False) as pipe:
        for key in (SEAT, f"{LOGIN}:2", "nothing", f"{LOGIN}:0"):
            pipe.get(key)
        assert pipe.execute() == ["3", "2", None, "0"]


@pytest.mark.feature("swarm-record-buckets")
def test_a_step_that_names_keys_of_both_buckets_is_refused_and_stores_nothing(
    client: StoreClient, records: Answering
) -> None:
    def both(redis: Commands) -> None:
        redis.set(SEAT, "eng")
        redis.set(LOGIN, "x")

    def transaction() -> Any:
        with client.pipeline() as pipe:
            pipe.set(SEAT, "eng").set(LOGIN, "x")
            return pipe.execute()

    def after_a_watch() -> Any:
        with client.pipeline() as pipe:
            pipe.watch(LOGIN)
            pipe.multi()
            pipe.set(SEAT, "eng")
            return pipe.execute()

    refused = [transaction, after_a_watch, lambda: client.mget(SEAT, LOGIN)]
    refused += [lambda keys=keys: step(client, both, Script("", keys)) for keys in ((SEAT,), (LOGIN,), ())]
    for act in refused:
        with pytest.raises(ResponseError, match="two NATS buckets"):
            act()
    assert records.names() == [GATE] and records.logins.names() == []


@pytest.mark.feature("swarm-record-buckets")
def test_a_watched_login_key_that_changed_stops_the_transaction(client: StoreClient) -> None:
    client.set(LOGIN, "1")
    with client.pipeline() as pipe:
        pipe.watch(LOGIN)
        assert pipe.get(LOGIN) == "1"
        client.set(LOGIN, "2")
        pipe.multi()
        pipe.set(LOGIN, "3")
        with pytest.raises(WatchError):
            pipe.execute()
    assert client.get(LOGIN) == "2"
