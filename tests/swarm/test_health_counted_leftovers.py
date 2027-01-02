"""Health reports a counted Codex record nothing runs behind and a counted account without a living login."""

import json
from dataclasses import asdict
from typing import Any

import pytest

from scripts.codex_session.binding import CONNECTED, ENDPOINTS, EXITED, RECORDS, TransportRecord
from scripts.hive import hive_state, registry
from scripts.swarm import status
from scripts.swarm.health import counted_leftovers
from scripts.swarm.store import RedisStore
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit
SLUG, NOW, HOUR = "sw", 1_798_900_000_000, 3_600_000


@pytest.fixture
def store() -> RedisStore:
    found: Any = RedisStore(StoreDouble())
    fields = {"heartbeat_at": NOW, "beat_at": NOW, "slots": [{"harness": "codex", "account": "my-alpha"}]}
    hive_state.indexed(found.redis, "hive-a", True)
    registry.beat(found.redis, "hive-a", fields)
    registry.join(found.redis, "hive-a", "pod-live", NOW)
    return found


def add(store: RedisStore, name: str, raw: str = "", **changes: Any) -> None:
    fields: dict[str, Any] = {"state": CONNECTED, "host_id": "pod-live", "account": "my_alpha", **changes}
    record = TransportRecord(name, 1, "eng-1@sw", f"engineer@{name}", "t1", f"unix:///{name}", **fields)
    store.redis.hset(store.key(SLUG, RECORDS), name, raw or json.dumps(asdict(record)))
    store.redis.hset(store.key(SLUG, ENDPOINTS), record.endpoint_ref, name)


def found(store: RedisStore) -> list[tuple[str, tuple[str, ...]]]:
    rows = counted_leftovers.findings(store, SLUG, registry.hives(store.redis), NOW)
    return [(row.subject, row.evidence) for row in rows]


@pytest.mark.feature("balance-drift-finding")
def test_living_records_on_known_accounts_raise_nothing(store: RedisStore) -> None:
    add(store, "live")
    add(store, "default-login", account="")
    add(store, "ended", state=EXITED, account="ghost", host_id="pod-gone")
    add(store, "swept-soon", host_id="pod-gone", last_transport_activity=NOW - 24 * HOUR)
    assert found(store) == []


@pytest.mark.feature("balance-drift-finding")
def test_a_record_the_sweep_left_on_a_gone_machine_is_reported(store: RedisStore) -> None:
    add(store, "gone", host_id="pod-gone", last_transport_activity=NOW - 25 * HOUR - 1)
    add(store, "torn", raw="{not json")
    assert found(store) == [("records", ("engineer@gone on pod-gone", "1 unreadable"))]


@pytest.mark.feature("balance-drift-finding")
def test_a_counted_account_without_a_login_in_any_live_hive_is_reported(store: RedisStore) -> None:
    add(store, "one", account="ghost")
    add(store, "two", account="ghost")
    assert found(store) == [("ghost", ("engineer@one", "engineer@two"))]


@pytest.mark.feature("balance-drift-finding")
def test_nothing_is_judged_while_no_hive_is_live(store: RedisStore) -> None:
    add(store, "gone", host_id="pod-gone", account="ghost")
    assert counted_leftovers.findings(store, SLUG, [], NOW) == []


@pytest.mark.feature("balance-drift-finding")
def test_swarm_status_carries_the_finding(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm.store import SwarmConfig

    store.create(SwarmConfig(SLUG, ".", 1, 0))
    add(store, "one", account="ghost")
    monkeypatch.setattr(status, "now_ms", lambda: NOW)

    rows = status.findings(store, SLUG, store.config(SLUG), [], [])

    assert [row["subject"] for row in rows if row["kind"] == counted_leftovers.KIND] == ["ghost"]
