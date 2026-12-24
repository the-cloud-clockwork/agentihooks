import json
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import registry
from scripts.swarm.store import RedisStore
from scripts.swarm_v2 import quota
from scripts.swarm_v2.kubernetes import approved

pytestmark = pytest.mark.unit

NOW_MS = 1_800_000_000_000
HOUR = 3600
ACCOUNTS = [f"account-{number}" for number in range(6)]


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    return RedisStore(fakeredis.FakeRedis(decode_responses=True))


def hive(store: RedisStore, name: str, used: dict[str, float], observed_ms: int) -> None:
    registry.update(store.redis, name, ["max-agents=8"])
    registry.beat(store.redis, name, {"heartbeat_at": NOW_MS, "slots": []})
    reset = NOW_MS // 1000 + 48 * HOUR
    store.redis.set(
        f"{registry.key(name)}:quota",
        json.dumps(
            {
                f"claude:{account}": {
                    "five_hour": {"used": 0.0, "resets_at": NOW_MS // 1000 + HOUR},
                    "seven_day": {"used": week, "resets_at": reset},
                    "observed_at": observed_ms / 1000,
                }
                for account, week in used.items()
            }
        ),
    )


def route(store: RedisStore, accounts: list[str]) -> approved.AccountRoute:
    observations = quota.QuotaObservations(store, "sw", Mock(), clock=lambda: NOW_MS)
    return approved.AccountRoute(lambda: accounts, observations, dict, "claude")


def commands(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []
    execute = store.redis.execute_command

    def counted(*args: Any, **options: Any) -> Any:
        asked.append(args[0])
        return execute(*args, **options)

    monkeypatch.setattr(store.redis, "execute_command", counted)
    return asked


@pytest.mark.feature("quota-account-listing-one-read")
@pytest.mark.parametrize("listing", ["rows", "banded_rows"])
def test_a_listing_reads_the_hives_once_however_many_accounts(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, listing: str
) -> None:
    hive(store, "one", dict.fromkeys(ACCOUNTS, 10.0), NOW_MS)
    hive(store, "two", dict.fromkeys(ACCOUNTS, 20.0), NOW_MS - 1000)
    asked = commands(store, monkeypatch)
    assert len(getattr(route(store, ACCOUNTS[:1]), listing)(6, NOW_MS / 1000)) == 1
    single = list(asked)
    asked.clear()
    assert len(getattr(route(store, ACCOUNTS), listing)(6, NOW_MS / 1000)) == len(ACCOUNTS)
    assert asked == single != []


@pytest.mark.feature("quota-account-listing-one-read")
def test_a_listing_keeps_each_accounts_own_newest_reading(store: RedisStore) -> None:
    hive(store, "one", {"account-0": 10.0, "account-1": 50.0}, NOW_MS)
    hive(store, "two", {"account-0": 20.0, "account-1": 60.0}, NOW_MS - 1000)
    newest = quota.Observation(
        "account-1",
        "claude",
        "exe",
        1,
        NOW_MS + 1,
        "allowed",
        0.0,
        70.0,
        NOW_MS // 1000 + HOUR,
        NOW_MS // 1000 + 48 * HOUR,
    )
    store.redis.hset(quota.latest_key("claude"), "account-1", quota.encode(newest))
    rows = route(store, ACCOUNTS[:3]).banded_rows(6, NOW_MS / 1000)
    assert [(row.name, row.week_left) for row in rows] == [
        ("account-0", 90.0),
        ("account-1", 30.0),
        ("account-2", None),
    ]


@pytest.mark.feature("quota-account-listing-one-read")
def test_the_next_listing_reads_again(store: RedisStore) -> None:
    listed = route(store, ACCOUNTS[:1])
    hive(store, "one", {"account-0": 10.0}, NOW_MS)
    assert [row.week_left for row in listed.banded_rows(6, NOW_MS / 1000)] == [90.0]
    hive(store, "one", {"account-0": 40.0}, NOW_MS)
    assert [row.week_left for row in listed.banded_rows(6, NOW_MS / 1000)] == [60.0]
