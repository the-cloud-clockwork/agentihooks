import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.drills import work_ledger
from scripts.events.config import BusConfig
from scripts.events.nats import NatsBus
from scripts.inbox import record_client
from scripts.inbox.record_client import StoreClient
from scripts.swarm import store
from tests.drills.test_work_ledger import live as live
from tests.drills.test_work_ledger import seed


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("live", ["records"], indirect=True)
def test_live_capture_reads_nats_records_without_redis(
    live: tuple[NatsBus, Any, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus, client, url = live
    assert isinstance(client, StoreClient)
    seed(bus, client)
    client.hset(f"{store.PREFIX}:drill:agents", "engineer-one", "{}")
    client.hset(
        f"{store.PREFIX}:drill:reclaims",
        "engineer-one",
        json.dumps({"task": "task-one", "generation": 1, "continue_from": "preserved"}),
    )
    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE", "records")
    output = tmp_path / "snapshot.json"
    store._pooled_client.cache_clear()
    try:
        with (
            patch.object(record_client, "open_records", return_value=client.store),
            patch("redis.Redis.execute_command", side_effect=AssertionError("Redis contacted")),
            patch.object(
                work_ledger.BusConfig, "from_environ", return_value=BusConfig(backend="nats", url=url, scoped=True)
            ),
            patch.object(work_ledger.ledger, "resource", return_value=[]),
            patch("nats.js.client.JetStreamContext.publish", side_effect=AssertionError("published")),
        ):
            assert work_ledger.main(["snapshot", "--swarm", "drill", "--out", str(output)]) == 0
    finally:
        store._pooled_client.cache_clear()
    result = json.loads(output.read_text())
    assert any(row["kind"] == "task" and row["owner"] == "engineer-one" for row in result["work"])
    assert any(row["kind"] == "inbox" and row["key"] == "mail-one" for row in result["work"])
    assert result["reclaims"]["drill"]["engineer-one"]["continue_from"] == "preserved"


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize(
    ("reader", "source"),
    [("bus_sources", "NATS"), ("inbox_work", "inbox"), ("registry_sources", "registry"), ("redis_tasks", "claims")],
)
def test_unreadable_source_names_failure_and_writes_no_snapshot(
    live: tuple[NatsBus, Any, str], tmp_path: Path, reader: str, source: str
) -> None:
    _, client, url = live
    output = tmp_path / "snapshot.json"
    with (
        patch.object(work_ledger.store, "redis_client", return_value=client),
        patch.object(
            work_ledger.BusConfig, "from_environ", return_value=BusConfig(backend="nats", url=url, scoped=True)
        ),
        patch.object(work_ledger.ledger, "resource", return_value=[]),
        patch.object(work_ledger, reader, side_effect=OSError("unreadable")),
    ):
        with pytest.raises(RuntimeError, match=source):
            work_ledger.main(["snapshot", "--swarm", "drill", "--out", str(output)])
    assert not output.exists()
