import asyncio
import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import nats
import pytest
from nats.js import JetStreamContext

from scripts.drills import work_ledger
from scripts.drills.work_sources import reading
from scripts.events.config import BusConfig
from scripts.events.nats import NatsBus
from scripts.events.subjects import stream_name
from scripts.inbox import record_client
from scripts.inbox.record_client import StoreClient
from scripts.swarm import store
from tests.drills.test_work_ledger import live as live
from tests.drills.test_work_ledger import seed


@contextmanager
def without_redis(client: StoreClient, url: str, monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """The store's own opening on records, with a Redis address nothing listens on."""
    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE", "records")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_REDIS_URL", "redis://127.0.0.1:1/0")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_REDIS_URL", raising=False)
    store._pooled_client.cache_clear()
    try:
        with (
            patch.object(record_client, "open_records", return_value=client.store.records),
            patch.object(
                work_ledger.BusConfig, "from_environ", return_value=BusConfig(backend="nats", url=url, scoped=True)
            ),
            patch.object(work_ledger.ledger, "resource", return_value=[]),
        ):
            yield
    finally:
        store._pooled_client.cache_clear()


async def delete_stream(url: str, name: str) -> None:
    nc = await nats.connect(url)
    try:
        await nc.jetstream().delete_stream(name)
    finally:
        await nc.close()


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
    output = tmp_path / "snapshot.json"
    with (
        without_redis(client, url, monkeypatch),
        patch("redis.Redis.execute_command", side_effect=AssertionError("Redis contacted")),
        patch.object(JetStreamContext, "publish", side_effect=AssertionError("published")),
    ):
        assert work_ledger.main(["snapshot", "--swarm", "drill", "--out", str(output)]) == 0
    result = json.loads(output.read_text())
    assert any(row["kind"] == "task" and row["owner"] == "engineer-one" for row in result["work"])
    assert any(row["kind"] == "inbox" and row["key"] == "mail-one" for row in result["work"])
    assert result["reclaims"]["drill"]["engineer-one"]["continue_from"] == "preserved"


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("live", ["records"], indirect=True)
@pytest.mark.parametrize(
    ("stream", "source"),
    [("KV_drill-records", "swarm store"), (stream_name("drill", "STATE_spoke-work"), "NATS streams and state")],
)
def test_lost_source_fails_the_snapshot_by_name(
    live: tuple[NatsBus, Any, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stream: str, source: str
) -> None:
    bus, client, url = live
    seed(bus, client)
    asyncio.run(delete_stream(url, stream))
    output = tmp_path / "snapshot.json"
    with without_redis(client, url, monkeypatch):
        with pytest.raises(RuntimeError, match=f"the {source} could not be read"):
            work_ledger.main(["snapshot", "--swarm", "drill", "--out", str(output)])
    assert not output.exists()


@pytest.mark.feature("drill-work-ledger")
def test_unreadable_ledger_exit_is_named_and_the_innermost_source_wins() -> None:
    with pytest.raises(RuntimeError, match="^the claims could not be read: SystemExit: unauthenticated$"):
        with reading("whole store"), reading("claims"):
            raise SystemExit("unauthenticated")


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
