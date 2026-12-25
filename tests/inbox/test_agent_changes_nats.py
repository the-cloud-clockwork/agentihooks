"""What a service that holds the agent list and the execution fence is sent after one agent changed, in bytes."""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events.request_counts import RequestCounts
from scripts.swarm.store import RedisStore
from scripts.tick.adapters.records_redis import RedisRecords
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

pytestmark = pytest.mark.xdist_group("nats-inbox")
SLUG = "rig"
ROW = {"state": "working", "pad": "x" * 1950}


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("agent-changes") / "nats") as address:
        yield address


@pytest.fixture
def client(url: str, request: pytest.FixtureRequest) -> Iterator[Any]:
    with opened(url, f"agent-changes-{abs(hash(request.node.name))}") as records:
        yield records


def _write(client: Any, names: list[str], state: str) -> None:
    row = {**ROW, "state": state}
    client.hset(RedisStore(client).key(SLUG, "agents"), mapping={name: json.dumps(row) for name in names})
    fence = RedisRecords(client).key(SLUG, "executions")
    client.hset(fence, mapping={name: json.dumps({"r": 1, "v": row}) for name in names})


def _states(client: Any) -> tuple[dict[str, str], dict[str, str]]:
    """The state of each agent in the list and in the fence, read as RedisStore.agents reads both."""
    store: Any = RedisStore(client)
    listed, _ = store.projections(SLUG)
    fenced = RedisRecords(client).sections(SLUG, ("executions",))["executions"]
    held = {name: row.value for name, row in fenced.items()}
    return {name: row["state"] for name, row in listed.items()}, {name: row["state"] for name, row in held.items()}


@pytest.mark.integration
@pytest.mark.feature("record-list-copies")
@pytest.mark.parametrize(("agents", "least", "most"), [(330, 0.0, 0.02), (1100, 0.9, 1.1)])
def test_a_service_is_sent_one_row_after_one_agent_changed(client: Any, agents: int, least: float, most: float) -> None:
    """Of more than 1,024 names the server refuses to answer for the changes, so that list is read whole."""
    names = [f"eng-{number}" for number in range(agents)]
    _write(client, names, "working")
    counts = RequestCounts(Path(os.devnull))
    counts.attach(client.store.records.bus._nc)

    def read() -> tuple[tuple[dict[str, str], dict[str, str]], int]:
        counts.take()
        return _states(client), sum(row["bytes"] for row in counts.take())

    working = dict.fromkeys(names, "working")
    first, whole = read()
    assert first == (working, working) and whole > 2 * agents * 1950
    _write(client, names[7:8], "finished")
    changed, again = read()
    assert changed == ({**working, names[7]: "finished"},) * 2
    assert least * whole <= again < most * whole
