"""A held key is taken, renewed and dropped the same in memory, by the doubles, and on NATS records, by the steps."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import held_key
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened, shares

FILES = (*shares("tests/swarm/test_controller_replica.py", 2), *shares("tests/test_swarm_v2_executions_api.py", 5))
REPLACES_THE_SCRIPT = (
    "tests/test_swarm_v2_executions_api.py::test_a_failed_lock_release_keeps_the_committed_heartbeat",
)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("held") / "nats") as found:
        yield found


@pytest.fixture(params=["memory", "records"])
def client(request: pytest.FixtureRequest) -> Iterator[Any]:
    from tests.store_double import StoreDouble

    if request.param == "memory":
        fake = StoreDouble()
        fake.ping()
        yield fake
        return
    with opened(request.getfixturevalue("url"), f"held-{abs(hash(request.node.name))}") as records:
        yield records


@pytest.mark.feature("held-keys-on-records")
def test_only_the_holder_renews_and_drops_a_held_key(client: Any) -> None:
    assert not held_key.drop(client, "lock", "one")
    assert held_key.take(client, "lock", "one", 1_000)
    assert not held_key.take(client, "lock", "two", 90_000)
    assert 0 < client.pttl("lock") <= 1_000
    assert held_key.take(client, "lock", "one", 90_000)
    assert client.pttl("lock") > 1_000
    assert not held_key.drop(client, "lock", "two")
    assert client.get("lock") == "one"
    assert held_key.drop(client, "lock", "one")
    assert client.get("lock") is None
    assert held_key.take(client, "lock", "two", 1_000)


@pytest.mark.feature("held-keys-on-records")
def test_one_of_several_racing_holders_takes_the_key(client: Any) -> None:
    names = [f"holder-{number}" for number in range(8)]
    with ThreadPoolExecutor(4) as pool:
        taken = list(pool.map(lambda name: held_key.take(client, "lock", name, 60_000), names))
    assert taken.count(True) == 1
    assert client.get("lock") == names[taken.index(True)]


@pytest.mark.feature("held-keys-on-records")
@pytest.mark.parametrize("name", FILES)
def test_the_lock_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, name, tmp_path / "stored", REPLACES_THE_SCRIPT)
