import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import seat_priority
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.hive import account_slots, registry
from scripts.hub import preemption
from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble

SLUG = "priority-proof"


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1, engine="events"))
    ledger = SimpleNamespace(
        metadata=lambda slug: {"_meta": {"rev": 1}},
        state=lambda slug: {"tasks": [], "phases": [], "freezes": []},
    )
    now = SimpleNamespace(ms=1_000)
    monkeypatch.setattr(store.redis.server.records(), "now_ms", lambda: now.ms)
    bus = open_bus(BusConfig(backend="memory"))
    bucket = bus.state("account-slots")
    monkeypatch.setattr(
        preemption.factory, "open_bus", Mock(return_value=SimpleNamespace(state=bus.state, close=Mock()))
    )
    registry.register(store.redis, "one", "one", ["/repo"])
    reactor = preemption.Preemption(store, cast(Any, ledger), clock=lambda: now.ms)
    yield SimpleNamespace(store=store, reactor=reactor, now=now, bus=bus, bucket=bucket)
    bus.close()
    store.redis.close()


def remember(rig: SimpleNamespace, lane: str = "expert", resource: str = "hive:one") -> seat_priority.Request:
    request = seat_priority.Request(f"{SLUG}/empty-seat", lane)
    seat_priority.remember(rig.store.redis, resource, request, "the actual refusing line")
    raw = json.loads(rig.store.redis.hget(seat_priority.key(resource), request.identity))
    rig.now.ms = raw["since"]
    return request


def notices(rig: SimpleNamespace) -> list[str]:
    return [
        item.text
        for item in InboxStore(rig.store.redis).open_items(f"master@{SLUG}")
        if item.ref.startswith("seat-priority-overdue:")
    ]


@pytest.mark.parametrize("lane", ["master", "expert"])
@pytest.mark.parametrize("resource", ["hive:one", "slots:one", f"swarm:{SLUG}"])
@pytest.mark.feature("seat-priority-overdue")
def test_an_empty_high_class_seat_reports_its_actual_refusal_at_two_minutes(
    rig: SimpleNamespace, lane: str, resource: str
) -> None:
    remember(rig, lane, resource)
    rig.now.ms += 119_999
    rig.reactor.poll()
    assert notices(rig) == []

    rig.now.ms += 1
    rig.reactor.poll()
    assert len(notices(rig)) == 1
    assert "the actual refusing line" in notices(rig)[0]
    assert lane in notices(rig)[0]


@pytest.mark.feature("seat-priority-overdue")
def test_refreshing_the_refusal_preserves_one_notice_for_the_episode(rig: SimpleNamespace) -> None:
    request = remember(rig)
    rig.now.ms += 120_000
    rig.reactor.poll()
    assert len(notices(rig)) == 1

    seat_priority.remember(rig.store.redis, "hive:one", request, "a later refusing line")
    rig.now.ms += 120_000
    rig.reactor.poll()
    assert len(notices(rig)) == 1


@pytest.mark.feature("seat-priority-overdue")
def test_one_episode_across_resources_keeps_one_notice_when_its_oldest_wait_clears(rig: SimpleNamespace) -> None:
    request = remember(rig)
    seat_priority.remember(rig.store.redis, "slots:one", request, "slot refuses too")
    rig.now.ms += 120_000
    rig.reactor.poll()
    assert len(notices(rig)) == 1

    seat_priority.forget(rig.store.redis, "hive:one", request.identity)
    rig.now.ms += 120_000
    rig.reactor.poll()
    assert len(notices(rig)) == 1


@pytest.mark.feature("seat-priority-overdue")
def test_seating_ends_the_episode_and_a_later_vacancy_can_report_again(rig: SimpleNamespace) -> None:
    request = remember(rig)
    rig.now.ms += 120_000
    rig.reactor.poll()
    assert len(notices(rig)) == 1

    seat_priority.forget_owner(rig.store.redis, request.identity)
    rig.now.ms += 60_000
    rig.reactor.poll()
    remember(rig)
    rig.now.ms += 120_000
    rig.reactor.poll()
    assert len(notices(rig)) == 2


@pytest.mark.parametrize("lane", ["slave", "eng"])
@pytest.mark.feature("seat-priority-overdue")
def test_lower_class_waits_do_not_raise_empty_high_class_notices(rig: SimpleNamespace, lane: str) -> None:
    remember(rig, lane)
    rig.now.ms += 240_000
    rig.reactor.poll()
    assert notices(rig) == []


@pytest.mark.feature("seat-priority-overdue")
def test_a_seated_high_class_is_not_reported_empty_because_an_old_wait_remains(rig: SimpleNamespace) -> None:
    remember(rig)
    rig.store.put_agent(SLUG, AgentRecord("seated", "expert", "empty-seat"))
    rig.now.ms += 120_000
    rig.reactor.poll()
    assert notices(rig) == []


@pytest.mark.feature("seat-priority-overdue")
def test_a_paused_swarm_is_not_reported_as_a_failed_high_class_launch(rig: SimpleNamespace) -> None:
    remember(rig)
    rig.store.update(SLUG, state="paused")
    rig.now.ms += 120_000
    rig.reactor.poll()
    assert notices(rig) == []


@pytest.mark.feature("seat-priority-overdue")
def test_account_and_quota_waits_use_the_same_two_minute_notice(rig: SimpleNamespace) -> None:
    request = seat_priority.Request(f"{SLUG}/empty-seat", "expert")
    slots = account_slots.Slots(rig.bus, "one", lambda: {"slots": []}, clock=lambda: rig.now.ms)
    slots.wait("next", "codex", "account", request, "the account quota refusing line")
    entry = rig.bucket.get(account_slots.key("codex", "account"))
    assert entry is not None
    assert request.identity in json.loads(entry.value)["waits"]
    rig.now.ms += 120_000
    rig.reactor.poll()
    assert len(notices(rig)) == 1
    assert "the account quota refusing line" in notices(rig)[0]


@pytest.mark.feature("seat-priority-overdue")
def test_a_lineage_without_an_eligible_account_reports_its_persistent_refusal(rig: SimpleNamespace) -> None:
    from scripts.swarm import expert_lineage
    from tests.swarm.expert_fixture import MASTER
    from tests.swarm.test_expert_mission import GOOD

    lineage = expert_lineage.start(rig.store, SLUG, GOOD, "/missions/proof.md", "high", MASTER, rig.now.ms)
    expert_lineage.launch_waited(rig.store, SLUG, lineage.id, "no eligible account", rig.now.ms)
    rig.now.ms += 119_999
    rig.reactor.poll()
    assert notices(rig) == []
    rig.now.ms += 1
    expert_lineage.launch_waited(rig.store, SLUG, lineage.id, "the latest account refusal", rig.now.ms)
    rig.reactor.poll()
    assert len(notices(rig)) == 1
    assert "the latest account refusal" in notices(rig)[0]
