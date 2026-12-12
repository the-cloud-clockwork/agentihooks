import json
import os
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events import factory
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import account_slots, registry
from scripts.hub import admission_seats, preemption
from scripts.inbox.store import InboxStore
from scripts.swarm import capacity, offer_quota, preempt, readiness
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
SLUG = "sw"


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0, engine="events"))
    holder = store.start_execution(
        SLUG,
        AgentRecord(
            store.next_name(SLUG, "eng", 1_000),
            "eng",
            "lower",
            harness="claude",
            account="a",
            hive="remote",
            seat=f"eng-1@{SLUG}",
        ),
    )
    store.claim(SLUG, "lower", holder.name, 600_000)
    rows: dict[str, dict[str, Any]] = {
        "lower": {"id": "lower", "lane": "eng", "state": "claimed", "claimed_by": holder.name},
        "urgent": {"id": "urgent", "lane": "eng", "state": "open", "rank": "urgent"},
    }
    ledger: Any = SimpleNamespace(
        metadata=lambda slug: {"_meta": {"rev": 1}},
        state=lambda slug: {"tasks": list(rows.values()), "phases": [], "freezes": []},
    )
    records: dict[str, dict[str, Any]] = {
        hive: {"capabilities": ["python"], "slots": [{"harness": "claude", "account": "a", "cap": 1}]}
        for hive in (readiness.ROOT, "remote")
    }
    monkeypatch.setattr(registry, "show", lambda redis, hive: records.get(hive))
    quotas = [capacity.Account("claude", account, "OPEN", 0, 90, 90, cap=1) for account in ("a", "b")]
    now = SimpleNamespace(ms=1_000)

    def accounts(
        environ: dict[str, str], seconds: float, refresh: bool = False, redis: Any = None
    ) -> list[capacity.Account]:
        exact = environ == dict(os.environ) and seconds == now.ms / 1_000 and not refresh and redis is store.redis
        return quotas if exact else []

    monkeypatch.setattr(offer_quota, "accounts", accounts)
    bus: Any = open_bus(BusConfig(), clock=lambda: 1_000)
    monkeypatch.setattr(factory, "open_bus", Mock(return_value=SimpleNamespace(state=bus.state, close=Mock())))
    reactor = preemption.Preemption(store, ledger, clock=lambda: now.ms)
    yield SimpleNamespace(store=store, holder=holder, rows=rows, records=records, now=now, reactor=reactor, bus=bus)
    bus.close()
    store.redis.close()


def asks(rig: SimpleNamespace) -> list[str]:
    rig.reactor.poll()
    rig.now.ms += preemption.INTERVAL_MS
    rig.reactor.poll()
    return [
        agent.task
        for agent in rig.store.agents(SLUG)
        for item in InboxStore(rig.store.redis).open_items(agent.name)
        if item.ref.startswith(f"{preempt.REF}:")
    ]


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize("hive", [readiness.ROOT, ""])
def test_workstation_task_asks_a_workstation_holder(rig: SimpleNamespace, hive: str) -> None:
    rig.rows["urgent"]["workstation"] = True
    rig.store.put_agent(SLUG, replace(rig.holder, hive=hive))

    assert asks(rig) == ["lower"]


@pytest.mark.feature("hub-preemption-placeable-hive")
def test_workstation_task_never_asks_a_remote_holder(rig: SimpleNamespace) -> None:
    rig.rows["urgent"]["workstation"] = True

    assert asks(rig) == []
    assert rig.store.claimant(SLUG, "lower") == rig.holder.name


@pytest.mark.feature("hub-preemption-placeable-hive")
def test_workstation_task_skips_a_higher_ranked_remote_victim(rig: SimpleNamespace) -> None:
    rig.rows["urgent"]["workstation"] = True
    rig.rows["lower"]["rank"] = "high"
    rig.store.put_agent(SLUG, replace(rig.holder, hive=readiness.ROOT))
    remote = rig.store.start_execution(
        SLUG,
        AgentRecord(
            rig.store.next_name(SLUG, "eng", 1_001),
            "eng",
            "remote-task",
            harness="claude",
            account="a",
            hive="remote",
            seat=f"eng-2@{SLUG}",
        ),
    )
    rig.rows["remote-task"] = {"id": "remote-task", "lane": "eng", "state": "claimed", "claimed_by": remote.name}
    rig.store.claim(SLUG, "remote-task", remote.name, 600_000)

    assert asks(rig) == ["lower"]


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, ["lower"]),
        ({"hive": "remote"}, ["lower"]),
        ({"needs": ["python"]}, ["lower"]),
        ({"hive": "elsewhere"}, []),
        ({"needs": ["headed"]}, []),
    ],
)
def test_remote_preemption_respects_task_placement(
    rig: SimpleNamespace, fields: dict[str, Any], expected: list[str]
) -> None:
    rig.rows["urgent"].update(fields)

    assert asks(rig) == expected


@pytest.mark.feature("hub-preemption-placeable-hive")
def test_draining_hive_is_never_asked_to_release_work(rig: SimpleNamespace) -> None:
    rig.records["remote"]["draining"] = "yes"

    assert asks(rig) == []


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize("cap", [None, 0, 1])
def test_hive_accounts_must_fit_the_waiting_harness(rig: SimpleNamespace, cap: int | None) -> None:
    rig.rows["urgent"]["requires_harness"] = "codex"
    rig.records["remote"]["slots"] = [{"harness": "claude", "account": "a", "cap": cap}]

    assert asks(rig) == []


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize("cap", [None, 0])
def test_closed_compatible_account_cannot_be_released(rig: SimpleNamespace, cap: int | None) -> None:
    rig.records["remote"]["slots"][0]["cap"] = cap

    assert asks(rig) == []


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize(("account", "sessions", "expected"), [("a", 1, ["lower"]), ("a", 2, []), ("other", 1, [])])
def test_preemption_credits_only_the_departing_holders_account(
    rig: SimpleNamespace, account: str, sessions: int, expected: list[str]
) -> None:
    rig.store.put_agent(SLUG, replace(rig.holder, account=account))
    value = {"holders": {}, "hives": {"remote": {"sessions": sessions, "observed": [], "expires_ms": 700_000}}}
    key = account_slots.key("claude", "a")
    bucket = rig.bus.state("account-slots")
    bucket.create(key, json.dumps(value).encode())

    assert asks(rig) == expected
    assert json.loads(bucket.get(key).value) == value


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize("alternate", [False, True])
def test_quota_handoff_needs_an_account_other_than_its_predecessor(rig: SimpleNamespace, alternate: bool) -> None:
    rig.rows["urgent"]["handoff_envelope"] = {"reason": "quota", "launch": {"harness": "claude", "account": "a"}}
    if alternate:
        rig.records["remote"]["slots"].append({"harness": "claude", "account": "b", "cap": 1})

    assert asks(rig) == (["lower"] if alternate else [])


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize(
    ("state", "sessions", "five_left", "expected"),
    [("UNKNOWN", 0, 90, []), ("OPEN", 0, 1, []), ("OPEN", 1, 90, ["lower"]), ("OPEN", 2, 90, [])],
)
def test_preemption_respects_hub_quota_readings_and_release_credit(
    rig: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    sessions: int,
    five_left: float,
    expected: list[str],
) -> None:
    row = capacity.Account("claude", "a", state, sessions, five_left, 90, cap=1)
    monkeypatch.setattr(offer_quota, "accounts", lambda *args, **kwargs: [row])

    assert asks(rig) == expected


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize("slots", [False, True])
@pytest.mark.parametrize(("lanes", "expected"), [({}, ["lower"]), ({"eng": {"agent": "codex"}}, [])])
def test_lane_agent_must_permit_the_waiting_harness(
    rig: SimpleNamespace, slots: bool, lanes: dict[str, Any], expected: list[str]
) -> None:
    rig.rows["urgent"]["requires_harness"] = "claude"
    rig.store.update(SLUG, lanes=lanes)
    if not slots:
        del rig.records["remote"]["slots"]

    assert asks(rig) == expected


@pytest.mark.feature("hub-preemption-placeable-hive")
def test_one_account_slots_bus_serves_a_whole_pass(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_eng=2)
    other = rig.store.start_execution(
        SLUG,
        AgentRecord(
            rig.store.next_name(SLUG, "eng", 1_001),
            "eng",
            "other",
            harness="claude",
            account="b",
            hive="remote",
            seat=f"eng-2@{SLUG}",
        ),
    )
    rig.rows["other"] = {"id": "other", "lane": "eng", "state": "claimed", "claimed_by": other.name}
    rig.store.claim(SLUG, "other", other.name, 600_000)
    rig.rows["second"] = {"id": "second", "lane": "eng", "state": "open", "rank": "urgent"}
    rig.records["remote"]["slots"].append({"harness": "claude", "account": "b", "cap": 1})
    opened: Any = factory.open_bus

    assert sorted(asks(rig)) == ["lower", "other"]
    opened.assert_called_once_with(BusConfig.from_environ())
    opened.return_value.close.assert_called_once_with()


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize(
    ("hive", "now", "cap", "free"),
    [("remote", 1_000, 1, False), ("remote", 2_000, 1, True), ("other", 1_000, 1, True), ("remote", 1_000, 2, True)],
)
def test_open_account_bucket_checks_live_hive_occupancy(
    rig: SimpleNamespace, hive: str, now: int, cap: int, free: bool
) -> None:
    bucket = rig.bus.state("account-slots")
    key = account_slots.key("claude", "a")
    value = {"holders": {"worker": {"hive": "remote", "expires_ms": 2_000}}, "hives": {}}
    bucket.create(key, json.dumps(value).encode())
    slots = [
        {"harness": "claude", "account": "a", "cap": cap},
        {"harness": "codex", "account": "b", "cap": 1},
    ]

    assert admission_seats.available(hive, slots, ("claude",), now, lambda: bucket) is free
    assert json.loads(bucket.get(key).value) == value
