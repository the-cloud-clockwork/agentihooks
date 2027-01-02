from collections.abc import Callable
from typing import Any

import pytest

from scripts.hive import registry
from scripts.swarm import capacity, expert_lineage, offer_quota
from scripts.swarm.store import AgentRecord
from tests.helpers import narrow_ledger
from tests.hive.test_hive_cap import _expert_waits, _refusals, _refused_only_once_full
from tests.hive.test_hive_cap import hives as hives
from tests.swarm.test_events_placement import rig as rig
from tests.swarm.test_readiness import SLUG, doc, snapshot, task


def _offer(found: Any, tasks: list[dict[str, Any]]) -> None:
    document = doc(tasks)
    admitter = found.rig.admitter
    admitter.ledger = narrow_ledger.DocLedger(document)
    admitter.source.snapshot = lambda slug: snapshot(
        document, claimed=[row["id"] for row in tasks if found.rig.store.claimant(slug, row["id"])]
    )
    narrow_ledger.viewed(admitter)
    found.offer(tasks)


def _accounts(monkeypatch: pytest.MonkeyPatch, claude: capacity.Account) -> list[capacity.Account]:
    rows = [claude, capacity.Account("codex", "codex-free", "OPEN", 0, None, 90, 8)]

    def read(environ: dict[str, str], now: float, refresh: bool = False, redis: Any = None) -> list[capacity.Account]:
        return list(rows)

    monkeypatch.setattr(offer_quota, "accounts", read)
    return rows


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
@pytest.mark.parametrize("hive", ["hive-a", "hive-b", "root"])
@pytest.mark.parametrize("closed", ["quota", "occupied"])
def test_an_expert_without_an_account_keeps_no_room_on_any_hive(
    hives: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, hive: str, closed: str
) -> None:
    found = hives(hive_a=48, hive_b=48, root=48)
    claude = capacity.Account(
        "claude", "claude-free", "OPEN", 0 if closed == "quota" else 8, None, 0 if closed == "quota" else 90, 8
    )
    _accounts(monkeypatch, claude)
    lineage = _expert_waits(found)
    found.runtime.spawn.return_value.value.harness = "codex"
    found.rig.admitter.count_waiting()
    rows = found.rig.admitter.source.snapshot(SLUG).doc["tasks"]
    engineer = next(row for row in rows if row["id"] == "plain")
    check = next(row for row in rows if row["id"] == "desk")
    engineer.update(requires_harness="codex")
    check.update(lane="ci", workstation=False, requires_harness="codex")
    found.offer([engineer, check])

    assert found.run(hive, ("eng", "ci")) == ["started", "started"]
    assert found.started() == ["plain", "desk"]
    assert expert_lineage.get(found.rig.store, SLUG, lineage).state == expert_lineage.RUNNING
    assert all(
        registry.slots_kept(registry.show(found.rig.redis, name) or {}, found.wall, registry.EXPERT_ROOM) == 0
        for name in ("hive-a", "hive-b", "root")
    )


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_the_hub_names_one_hive_with_an_account_for_a_waiting_expert(
    hives: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = hives(hive_a=48, hive_b=48)
    _accounts(monkeypatch, capacity.Account("claude", "claude-free", "OPEN", 0, None, 90, 8))
    lineage = _expert_waits(found)

    assert found.rig.admitter._expert_waiting() == {"hive-a": [(SLUG, lineage)]}


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_an_eligible_expert_reserves_no_hive_room_before_or_after_seating(hives: Callable[..., Any]) -> None:
    found = hives(hive_a=48, hive_b=48, root=48)
    lineage = _expert_waits(found)
    found.rig.admitter.count_waiting()

    def kept() -> list[str]:
        return [
            name
            for name in ("hive-a", "hive-b", "root")
            if registry.slots_kept(registry.show(found.rig.redis, name) or {}, found.wall, registry.EXPERT_ROOM)
        ]

    assert kept() == []
    _offer(found, [task("plain-a"), task("plain-b")])
    assert found.run("hive-a") == ["started"]
    assert found.run("hive-b") == ["started"]
    found.wall += expert_lineage.HOLD_MS + 1
    registry.beat(found.rig.redis, "hive-a", {"heartbeat_at": found.wall})
    found.rig.admitter.count_waiting()
    assert kept() == []
    name = found.rig.store.next_name(SLUG, "expert")
    found.rig.store.start_execution(
        SLUG, AgentRecord(name, "expert", lineage, seat=f"{lineage}@{SLUG}", started_at=2, hive="hive-a")
    )
    found.rig.admitter.count_waiting()
    assert kept() == []


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_account_changes_leave_waiting_expert_worker_room_available(
    hives: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = hives(hive_a=2)
    rows = _accounts(monkeypatch, capacity.Account("claude", "claude-free", "OPEN", 0, None, 90, 8))
    _expert_waits(found)
    found.works("hive-a")
    found.offer([task("plain", requires_harness="codex")])
    assert found.rig.admitter._full("hive-a", 0) == ""
    rows[0] = capacity.Account("claude", "claude-free", "OPEN", 8, None, 90, 8)
    found.rig.admitter.count_waiting()
    found.now += 30_000
    assert found.run("hive-a") == ["started"]


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_legacy_expert_marks_are_cleared_without_refusing_workers(
    hives: Callable[..., Any], capsys: pytest.CaptureFixture[str]
) -> None:
    found = hives(hive_a=1)
    _expert_waits(found)
    registry.keep_slots(found.rig.redis, "hive-a", 1, found.wall, registry.EXPERT_ROOM)
    for _ in range(2):
        found.rig.admitter.count_waiting()
        assert found.run("hive-a") == ["empty"]
        assert _refusals(capsys.readouterr().err) == []
        assert (
            registry.slots_kept(registry.show(found.rig.redis, "hive-a") or {}, found.wall, registry.EXPERT_ROOM) == 0
        )
    found.works("hive-a")
    _refused_only_once_full(found, capsys)


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
@pytest.mark.parametrize("incompatible", ["stale", "repository"])
def test_waiting_expert_compatibility_reserves_no_worker_room(hives: Callable[..., Any], incompatible: str) -> None:
    found = hives(hive_a=48, hive_b=48)
    changed = {"heartbeat_at": 0} if incompatible == "stale" else {"repos": ["/another-repo"]}
    registry.beat(found.rig.redis, "hive-a", changed)
    _expert_waits(found)
    found.rig.admitter.count_waiting()
    assert registry.slots_kept(registry.show(found.rig.redis, "hive-a") or {}, found.wall, registry.EXPERT_ROOM) == 0
    assert registry.slots_kept(registry.show(found.rig.redis, "hive-b") or {}, found.wall, registry.EXPERT_ROOM) == 0
    found.offer([task("plain")])
    assert found.run("hive-b") == ["started"]


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
@pytest.mark.parametrize("login_open", [True, False])
def test_a_waiting_stored_login_expert_reserves_no_worker_room(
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
    _expert_waits(found)
    found.rig.admitter.count_waiting()
    assert registry.slots_kept(registry.show(found.rig.redis, "hive-a") or {}, found.wall, registry.EXPERT_ROOM) == 0
    assert registry.slots_kept(registry.show(found.rig.redis, "hive-b") or {}, found.wall, registry.EXPERT_ROOM) == 0
    found.offer([task("plain", requires_harness="codex")])
    assert found.run("hive-a") == ["started"]


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
@pytest.mark.parametrize("waiting", [1, 2])
def test_each_worker_can_use_spare_hive_room_while_experts_wait(hives: Callable[..., Any], waiting: int) -> None:
    found = hives(hive_a=4)
    found.rig.store.update(SLUG, max_eng=4)
    for _ in range(waiting):
        _expert_waits(found)
    found.rig.admitter.count_waiting()
    record = registry.show(found.rig.redis, "hive-a") or {}
    assert registry.slots_kept(record, found.wall, registry.EXPERT_ROOM) == 0
    _offer(found, [task(f"plain-{number}") for number in range(4)])
    for _ in range(4):
        assert found.run("hive-a") == ["started"]
    assert found.run("hive-a") == ["held"]
