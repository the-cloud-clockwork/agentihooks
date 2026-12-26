"""The night watch swaps its state the same in memory, by its double, and on NATS records, by its step."""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm.health import night_watch
from scripts.swarm.redis_budget import Budget
from scripts.swarm.store import RedisStore
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened, shares

NOW = 1_800_000_000_000
STATE_FILES = (
    *shares("tests/swarm/test_night_watch.py", 8),
    "tests/swarm/test_night_watch_budget.py",
    "tests/swarm/test_night_watch_drill.py",
    "tests/swarm/health/test_night_watch_decisions.py",
    "tests/tick/steps/test_master_revive.py",
    "tests/tick/steps/test_night_watch.py",
    "tests/tick/test_night_watch_worker.py",
)
REPLACES_THE_SCRIPT = (
    "tests/tick/steps/test_master_revive.py::test_a_take_that_loses_its_compare_and_set_reads_the_budget_again",
    "tests/tick/steps/test_master_revive.py::test_a_take_that_keeps_losing_waits_one_revive_gap",
)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("night") / "nats") as found:
        yield found


@pytest.fixture(params=["memory", "records"])
def client(request: pytest.FixtureRequest) -> Iterator[Any]:
    from tests.store_double import StoreDouble

    if request.param == "memory":
        fake = StoreDouble()
        fake.ping()
        yield fake
        return
    with opened(request.getfixturevalue("url"), f"night-{abs(hash(request.node.name))}") as records:
        yield records


@pytest.mark.feature("night-watch-on-records")
def test_the_state_is_swapped_only_while_it_still_reads_as_expected(client: Any) -> None:
    budget = Budget(client, 60)
    assert not night_watch.swapped(budget, "state", "old", "new")
    assert client.get("state") is None
    assert night_watch.swapped(budget, "state", "", "first")
    assert not night_watch.swapped(budget, "state", "", "second")
    assert client.get("state") == "first"
    assert night_watch.swapped(client, "state", "first", "second")
    assert client.get("state") == "second"


@pytest.mark.feature("night-watch-on-records")
def test_only_one_of_several_racing_takes_gets_the_respawn(client: Any) -> None:
    store = RedisStore(client)
    with ThreadPoolExecutor(4) as pool:
        waits = list(pool.map(lambda _: night_watch.take_respawn(store, "sw", "master", NOW), range(4)))
    assert sorted(waits) == [0, *[NOW + night_watch.REVIVE_GAP_MS] * 3]
    assert json.loads(client.get(store.key("sw", night_watch.KEY))) == {"respawns": [NOW], "generation": 1}


@pytest.mark.feature("night-watch-on-records")
@pytest.mark.parametrize("name", STATE_FILES)
def test_the_night_watch_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, name, tmp_path / "stored", REPLACES_THE_SCRIPT)
