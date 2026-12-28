import json
from dataclasses import asdict
from typing import Any
from unittest.mock import patch

import pytest

from scripts.handoff import transfers
from scripts.hive import reports
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.handoff.test_observe_occupancy import observe_commands

pytestmark = pytest.mark.unit


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    from tests.store_double import StoreDouble

    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.setenv("SWARM_HIVE_ID", "workstation")
    result = RedisStore(StoreDouble())
    result.create(SwarmConfig("sw", "/repo", 1, 0))
    return result


def put_row(store: RedisStore, name: str, seat: str, successor: str, binding: dict[str, Any]) -> dict[str, Any]:
    row = {
        "id": name,
        "at": 1,
        "seat": seat,
        "successor": successor,
        "generation": 1,
        "binding": binding,
        "continuity": {"state": "pending"},
    }
    store.redis.hset(store.key("sw", "transfers"), name, json.dumps(row))
    store.redis.sadd(store.key("sw", "unbound", "transfers"), name)
    return row


def writes(
    store: RedisStore, direct: list[tuple[Any, ...]], batches: list[list[tuple[Any, ...]]]
) -> list[tuple[Any, ...]]:
    commands = direct + [command for batch in batches for command in batch]
    key = store.key("sw", "transfers")
    return [command for command in commands if command[0] in ("HSET", "WATCH") and key in command[1:]]


@pytest.mark.parametrize("reason", [None, "launch failed"])
@pytest.mark.feature("handoff-observe-occupants")
def test_an_absent_row_whose_binding_would_not_change_is_left_unwritten(store: RedisStore, reason: str | None) -> None:
    binding: dict[str, Any] = {"state": "absent", "at": 5, "session": "successor"}
    if reason:
        binding["reason"] = reason
    store.seats.occupy("eng-1@sw", "successor", 1)
    row = put_row(store, "transfer", "eng-1@sw", "successor", binding)
    with patch.object(transfers, "now_ms", return_value=99):
        direct, batches = observe_commands(store, set())
    assert transfers.get(store, "sw", "transfer") == row
    assert writes(store, direct, batches) == []


@pytest.mark.feature("handoff-observe-occupants")
def test_an_absent_row_whose_successor_turns_live_is_written_live(store: RedisStore) -> None:
    store.seats.occupy("eng-1@sw", "successor", 1)
    put_row(store, "transfer", "eng-1@sw", "successor", {"state": "absent", "at": 5, "session": "successor"})
    with patch.object(transfers, "now_ms", return_value=99):
        transfers.observe(store, "sw", {"successor"})
    assert transfers.get(store, "sw", "transfer")["binding"] == {"state": "live", "at": 99, "session": "successor"}


@pytest.mark.feature("handoff-observe-occupants")
def test_a_pending_row_whose_successor_is_gone_is_written_absent(store: RedisStore) -> None:
    store.seats.occupy("eng-1@sw", "successor", 1)
    put_row(store, "transfer", "eng-1@sw", "successor", {"state": "pending"})
    with patch.object(transfers, "now_ms", return_value=99):
        transfers.observe(store, "sw", set())
    assert transfers.get(store, "sw", "transfer")["binding"] == {"state": "absent", "at": 99, "session": "successor"}


@pytest.mark.feature("handoff-observe-occupants")
def test_hive_reports_are_read_once_for_every_host_in_one_round_trip(store: RedisStore) -> None:
    hosts = ["hive-a", "hive-b"]
    for index in range(12):
        name, seat, host = f"sw-eng-{index}", f"eng-{index}@sw", hosts[index % 2]
        agent = AgentRecord(
            name,
            "eng",
            f"t{index}",
            seat=seat,
            state="working",
            runtime_target={"host_id": host},
            execution_id=f"x{index}",
            generation=3,
        )
        store.redis.hset(store.key("sw", "executions"), agent.execution_id, json.dumps(asdict(agent)))
        store.redis.hset(store.key("sw", "agents"), agent.name, json.dumps(asdict(agent)))
        store.seats.occupy(seat, name, 1)
        put_row(store, f"transfer-{index}", seat, name, {"state": "pending"})
    for position, host in enumerate(hosts):
        listed = [f"sw-eng-{index}" for index in range(position, 12, 2) if index < 10]
        executions = {f"x{index}": {"name": f"sw-eng-{index}", "generation": 3} for index in range(position, 12, 2)}
        store.redis.set(reports.key(host), json.dumps({"names": listed, "panes": {}, "executions": executions}))
    direct, batches = observe_commands(store, set())
    report_keys = {reports.key(host) for host in hosts}
    commands = direct + [command for batch in batches for command in batch]
    assert [command for command in commands if command[0] == "GET" and command[1] in report_keys] == []
    assert [set(command[1:]) for command in commands if command[0] == "MGET"] == [report_keys]
    states = {row["id"]: row["binding"]["state"] for row in transfers.list_transfers(store, "sw")}
    assert states == {f"transfer-{index}": "live" if index < 10 else "absent" for index in range(12)}
