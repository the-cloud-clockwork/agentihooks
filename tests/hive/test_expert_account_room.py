from collections.abc import Callable
from typing import Any

import pytest

from scripts.hive import registry
from scripts.swarm import capacity, expert_lineage, offer_quota
from scripts.swarm.store import AgentRecord
from tests.hive.test_hive_cap import _expert_waits
from tests.hive.test_hive_cap import hives as hives
from tests.swarm.test_events_placement import rig as rig
from tests.swarm.test_readiness import SLUG, task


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
    found.offer([task("plain", requires_harness="codex"), task("check", lane="ci", requires_harness="codex")])

    assert found.run(hive, ("eng", "ci")) == ["started", "started"]
    assert found.started() == ["plain", "check"]
    assert expert_lineage.get(found.rig.store, SLUG, lineage).state == expert_lineage.RUNNING
    assert all(
        registry.slots_kept(registry.show(found.rig.redis, name), found.wall, registry.EXPERT_ROOM) == 0
        for name in ("hive-a", "hive-b", "root")
    )


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_an_eligible_expert_keeps_one_hive_until_seated(hives: Callable[..., Any]) -> None:
    found = hives(hive_a=48, hive_b=48, root=48)
    lineage = _expert_waits(found)
    found.rig.admitter.count_waiting()

    def kept() -> list[str]:
        return [
            name
            for name in ("hive-a", "hive-b", "root")
            if registry.slots_kept(registry.show(found.rig.redis, name), found.wall, registry.EXPERT_ROOM)
        ]

    assert kept() == ["hive-a"]
    found.offer([task("plain")])
    assert found.run("hive-a") == ["held"]
    assert found.run("hive-b") == ["started"]
    found.wall += expert_lineage.HOLD_MS + 1
    found.rig.admitter.count_waiting()
    assert kept() == ["hive-a"]
    name = found.rig.store.next_name(SLUG, "expert")
    found.rig.store.start_execution(
        SLUG, AgentRecord(name, "expert", lineage, seat=f"{lineage}@{SLUG}", started_at=2, hive="hive-a")
    )
    found.rig.admitter.count_waiting()
    assert kept() == []


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_account_loss_clears_an_existing_expert_hold(
    hives: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = hives(hive_a=2)
    rows = _accounts(monkeypatch, capacity.Account("claude", "claude-free", "OPEN", 0, None, 90, 8))
    _expert_waits(found)
    found.works("hive-a")
    found.offer([task("plain", requires_harness="codex")])
    assert found.run("hive-a") == ["held"]
    rows[0] = capacity.Account("claude", "claude-free", "OPEN", 8, None, 90, 8)
    found.rig.admitter.count_waiting()
    found.now += 30_000
    assert found.run("hive-a") == ["started"]


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_a_hive_reports_an_expert_room_hold_once_per_change(
    hives: Callable[..., Any], capsys: pytest.CaptureFixture[str]
) -> None:
    found = hives(hive_a=48)
    _expert_waits(found)
    found.rig.admitter.count_waiting()
    assert found.run("hive-a") == ["held"]
    assert "hive hive-a: the last measured room of the hive is kept for a waiting expert" in capsys.readouterr().err
    assert found.run("hive-a") == ["held"]
    assert "kept for a waiting expert" not in capsys.readouterr().err
    registry.keep_slots(found.rig.redis, "hive-a", 0, found.wall, registry.EXPERT_ROOM)
    assert found.run("hive-a") == ["empty"]
    found.rig.admitter.count_waiting()
    assert found.run("hive-a") == ["held"]
    assert "hive hive-a: the last measured room of the hive is kept for a waiting expert" in capsys.readouterr().err
