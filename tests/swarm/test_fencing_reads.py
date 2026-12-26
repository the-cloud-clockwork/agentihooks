import json
from dataclasses import asdict
from typing import Any

import pytest

from scripts.hive import scope
from scripts.swarm import fencing
from scripts.swarm.store import AgentRecord, RedisStore

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("archive_size", [1, 200])
def test_routing_and_roster_reads_do_not_transfer_the_execution_archive(
    monkeypatch: pytest.MonkeyPatch, archive_size: int
) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    agent = AgentRecord("eng-a", "eng", "task", execution_id="active", generation=2, hive="hive-a")
    store.project_agent("sw", agent)
    ended = {**asdict(agent), "input_prompt": "ended execution history " * 1000}
    archive = {f"old-{index}": {**ended, "execution_id": f"old-{index}"} for index in range(archive_size)}
    fencing.write(store, "sw", lambda doc: doc.update(executions={"active": asdict(agent)}, archive=archive))
    monkeypatch.setattr(scope, "joined", lambda redis: ["hive-a"])
    monkeypatch.setattr(scope, "member", lambda: "")
    current_key = fencing._states(store)._current
    touched: list[tuple[Any, ...]] = []
    store.redis.server.on_command = lambda *command: touched.append(command)
    assert scope.readings(store.redis, "sw", agent.name).endswith(":hive:hive-a:swarm")
    assert store.agents("sw")[0].hive == "hive-a"
    assert store.execution_occupants("sw") == {"": agent}
    assert not any(current_key in command for command in touched)
    store.redis.server.on_command = None
    assert fencing.read(store, "sw")["archive"] == archive


def test_lease_renewal_does_not_transfer_the_execution_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import lease
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    agent = AgentRecord("eng-a", "eng", "task", execution_id="active", generation=2, hive="hive-a")
    store.project_agent("sw", agent)
    ended = {**asdict(agent), "input_prompt": "ended execution history " * 1000}
    archive = {f"old-{index}": {**ended, "execution_id": f"old-{index}"} for index in range(400)}
    fencing.write(store, "sw", lambda doc: doc.update(archive=archive))
    monkeypatch.setattr(lease, "now_ms", lambda saved: 1000)
    held = lease.acquire(store, "sw", "home")
    assert held is not None
    current_key = fencing._states(store)._current
    touched: list[tuple[Any, ...]] = []
    store.redis.server.on_command = lambda *command: touched.append(command)
    monkeypatch.setattr(lease, "now_ms", lambda saved: 50000)
    assert lease.renew(store, "sw", held) == held
    assert lease.current(store, "sw") == held
    assert not any(current_key in command for command in touched)


def test_the_lease_cache_never_changes_what_read_executions_returns() -> None:
    from scripts.swarm import lease
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    agent = AgentRecord("eng-a", "eng", "task", execution_id="active", generation=2, hive="hive-a")
    store.project_agent("sw", agent)
    fencing.write(store, "sw", lambda doc: doc.update(executions={"active": asdict(agent)}))
    lease.acquire(store, "sw", "home")
    before = fencing.read_executions(store, "sw")
    held = lease.current(store, "sw")
    assert held is not None
    lease.renew(store, "sw", held)
    assert fencing.read_executions(store, "sw") == before == {"active": asdict(agent)}


def test_a_legacy_writer_cannot_leave_stale_routing_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import state
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    agent = AgentRecord("eng-a", "eng", "task", execution_id="active", generation=1, hive="hive-a")
    store.project_agent("sw", agent)
    fencing.write(store, "sw", lambda doc: doc.update(executions={"active": asdict(agent)}))
    assert store.agents("sw")[0].hive == "hive-a"
    states = state.for_store(store, fencing.BUCKET)
    entry = states.get("sw")
    assert entry is not None
    doc = json.loads(entry.value)
    doc["executions"]["active"]["hive"] = "hive-b"
    states.update("sw", json.dumps(doc).encode(), entry.revision)
    assert store.agents("sw")[0].hive == "hive-b"


def test_execution_and_name_sections_share_the_lightweight_projection(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    row = {"name": "agent", "generation": 1}
    fencing.write(store, "sw", lambda doc: doc.update(executions={"attempt": row}))

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("combined execution projection read the full document")

    monkeypatch.setattr(fencing, "_entry", forbidden)
    found = fencing.WholeDocumentRecords(store).sections("sw", ("executions", fencing.BY_NAME))
    assert {key: record.value for key, record in found["executions"].items()} == {"attempt": row}
    assert {key: record.value for key, record in found[fencing.BY_NAME].items()} == {"agent": "attempt"}
