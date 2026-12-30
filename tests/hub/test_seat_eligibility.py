from collections.abc import Callable
from dataclasses import asdict
from typing import Any

import pytest

from scripts import seat_priority as p
from scripts.hive import account_slots, registry
from scripts.swarm import capacity, offer_quota
from tests.hive.test_expert_account_room import _accounts
from tests.hive.test_hive_cap import hives as hives
from tests.swarm.test_events_placement import rig as rig
from tests.swarm.test_readiness import SLUG


def _request(hive: str = "hive-a", *, dry_run: bool = False) -> dict[str, Any]:
    return {
        "op": "priority_wait",
        "hive": hive,
        "harness": "claude",
        "priority": asdict(p.Request(f"{SLUG}/native-expert", "eng", "expert", hive, f"{SLUG}/native-task")),
        "reason": "hive room cap: no physical place",
        "dry_run": dry_run,
    }


def _waiting(found: Any, hive: str = "hive-a", *, dry_run: bool = False) -> bool:
    return account_slots.asker(found.bus, SLUG, hive)(_request(hive, dry_run=dry_run))


@pytest.mark.feature("seat-priority-hive-order")
def test_a_native_expert_profile_without_a_lineage_gets_only_its_qualified_hive_wait(
    hives: Callable[..., Any],
) -> None:
    found = hives(hive_a=48, hive_b=48)
    assert _waiting(found) is True
    worker = p.Request("other/worker", "eng", "engineer")
    for resource in ("hive:hive-a", "slots:hive-a"):
        assert not p.check(found.rig.redis, worker, p.Room(resource, 1, 0), dry_run=True).allowed
    assert p.check(found.rig.redis, worker, p.Room("hive:hive-b", 1, 0), dry_run=True).allowed
    assert found.rig.store.agents(SLUG) == []


@pytest.mark.feature("seat-priority-hive-order")
@pytest.mark.parametrize("closed", ["quota", "occupied"])
def test_a_native_expert_without_an_eligible_account_holds_no_hive_or_slot(
    hives: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, closed: str
) -> None:
    found = hives(hive_a=48, hive_b=48)
    _accounts(
        monkeypatch,
        capacity.Account(
            "claude", "claude-free", "OPEN", 0 if closed == "quota" else 8, None, 0 if closed == "quota" else 90, 8
        ),
    )
    assert _waiting(found) is False
    for resource in ("hive:hive-a", "slots:hive-a"):
        assert found.rig.redis.hgetall(p.key(resource)) == {}


@pytest.mark.feature("seat-priority-hive-order")
def test_losing_native_account_eligibility_clears_only_its_local_place_waits(
    hives: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = hives(hive_a=48, hive_b=48)
    rows = _accounts(monkeypatch, capacity.Account("claude", "claude-free", "OPEN", 0, None, 90, 8))
    assert _waiting(found) is True
    other = p.Request("other/expert", "expert", owner="other/task")
    identity = p.Request(**_request()["priority"])
    for resource in ("hive:hive-a", "slots:hive-a"):
        p.remember(found.rig.redis, resource, other, "other waiting expert")
    p.remember(found.rig.redis, f"swarm:{SLUG}", identity, "swarm place")
    rows[:] = [capacity.Account("claude", "claude-free", "OPEN", 0, None, 0, 8)]
    assert _waiting(found) is False
    for resource in ("hive:hive-a", "slots:hive-a"):
        assert set(found.rig.redis.hgetall(p.key(resource))) == {other.identity}
    assert set(found.rig.redis.hgetall(p.key(f"swarm:{SLUG}"))) == {identity.identity}


@pytest.mark.feature("seat-priority-hive-order")
@pytest.mark.parametrize("login_open", [True, False])
def test_native_expert_qualification_uses_its_class_login_on_the_asking_hive(
    hives: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, login_open: bool
) -> None:
    from tests.hive.test_seat_class_placement import MARK

    found = hives(hive_a=48, hive_b=48)
    _accounts(monkeypatch, capacity.Account("claude", "claude-free", "OPEN", 0, None, 0 if login_open else 90, 8))
    found.rig.store.update(SLUG, classes={"expert": {"hives": "hive-a", "login": "slot:3", "remote": "on"}})
    registry.beat(
        found.rig.redis,
        "hive-a",
        {
            **MARK,
            "master_logins": [
                {"harness": "claude", "account": "stored-expert", "slot": 3, "week_left": 90 if login_open else 0}
            ],
        },
    )
    assert _waiting(found) is login_open
    assert _waiting(found, "hive-b") is False
    assert bool(found.rig.redis.hgetall(p.key("hive:hive-a"))) is login_open
    assert found.rig.redis.hgetall(p.key("hive:hive-b")) == {}


@pytest.mark.feature("seat-priority-hive-order")
def test_a_native_wait_requires_the_hub_to_permit_its_harness(
    hives: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = hives(hive_a=48)
    monkeypatch.setattr(offer_quota, "permitted", lambda *args: ("codex",))
    assert _waiting(found) is False
    assert found.rig.redis.hgetall(p.key("hive:hive-a")) == {}


@pytest.mark.feature("seat-priority-hive-order")
def test_native_qualification_dry_run_keeps_the_wait_store_unchanged(hives: Callable[..., Any]) -> None:
    found = hives(hive_a=48)
    assert _waiting(found, dry_run=True) is True
    assert found.rig.redis.hgetall(p.key("hive:hive-a")) == {}
    assert found.rig.redis.hgetall(p.key("slots:hive-a")) == {}


@pytest.mark.feature("seat-priority-hive-order")
def test_the_priority_wait_operation_keeps_the_subject_hive_binding(hives: Callable[..., Any]) -> None:
    found = hives(hive_a=48, hive_b=48)
    with pytest.raises(account_slots.Unavailable, match="bound to hive"):
        account_slots.asker(found.bus, SLUG, "hive-a")(_request("hive-b"))
    assert found.rig.redis.hgetall(p.key("hive:hive-b")) == {}
