"""The room hub admission keeps for a waiting expert on a hive whose measured room runs out before its cap."""

import json
from types import SimpleNamespace

import pytest

from scripts.hive import admission as hive_admission
from scripts.hive import headroom, registry
from scripts.swarm import expert_lineage, lease
from scripts.swarm.store import AgentRecord
from tests.hub.test_admission import SLUG, WAITING, _lineage_running, ask
from tests.hub.test_admission import rig as rig

ROOM_WAITING = "room for 1 more on the hive with 1 kept for expert lineages waiting for an expert"


def _measured(rig: SimpleNamespace, cap: str, room: int) -> None:
    """Hive A at that cap, with a fresh reading whose memory fits that many more agents."""
    total = 32_000
    reading = {
        "cpus": 8,
        "load1": 1.0,
        "load5": 1.0,
        "available_mb": (100 - hive_admission.HOST_PERCENT) * total // 100 + room * hive_admission.AGENT_MB,
        "total_mb": total,
        "agents": {},
        "pending": 0,
        "measured_at": lease.now_ms(rig.store),
    }
    registry.update(rig.store.redis, "hive-a", [f"max-agents={cap}"])
    registry.beat(rig.store.redis, "hive-a", {"repos": ["/repo"], "heartbeat_at": rig.admitter.clock()})
    rig.store.redis.set(headroom.key("hive-a"), json.dumps(reading))


@pytest.mark.feature("hub-admission-expert-room-reserve")
@pytest.mark.parametrize("cap", ["48", "auto"])
def test_a_waiting_expert_and_not_an_ordinary_task_gets_the_last_measured_room_of_a_hive_far_below_its_cap(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], cap: str
) -> None:
    lineage = _lineage_running(rig, monkeypatch, SLUG, "")
    _measured(rig, cap, 1)

    assert rig.admitter.admit(SLUG, ask()) == {"held": ROOM_WAITING}
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.ledger.writes == []
    assert capsys.readouterr().err.splitlines() == [
        f"hub: events admission swarm={SLUG} task=t1 hive=hive-a refused: {ROOM_WAITING}"
    ]

    name = rig.store.next_name(SLUG, "expert")
    expert = AgentRecord(name, "expert", lineage, seat=f"{lineage}@{SLUG}", started_at=2, hive="hive-a")
    rig.store.start_execution(SLUG, expert)
    admitted = rig.admitter.admit(SLUG, ask())

    assert admitted is not None
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]


@pytest.mark.feature("hub-admission-expert-room-reserve")
@pytest.mark.parametrize("read", [True, False])
def test_the_hub_holds_a_launch_beside_a_waiting_expert_with_measured_room_for_both_or_no_reading(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, read: bool
) -> None:
    _lineage_running(rig, monkeypatch, SLUG, "")
    _measured(rig, "48", 2)
    if not read:
        rig.store.redis.delete(headroom.key("hive-a"))

    admitted = rig.admitter.admit(SLUG, ask())

    assert admitted is not None and "kept for expert lineages waiting for an expert" in admitted.get("held", "")
    assert rig.store.claimant(SLUG, "t1") is None


@pytest.mark.feature("hub-admission-expert-room-reserve")
@pytest.mark.parametrize("cap, held", [("2", WAITING), ("48", ROOM_WAITING)])
def test_the_room_kept_for_a_waiting_lineage_stays_kept_after_the_old_limit(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, cap: str, held: str
) -> None:
    _lineage_running(rig, monkeypatch, SLUG, "")
    _measured(rig, cap, 1)
    assert rig.admitter.admit(SLUG, ask()) == {"held": held}

    rig.admitter.clock = lambda: 7_000 + expert_lineage.HOLD_MS - 1
    registry.beat(rig.store.redis, "hive-a", {"heartbeat_at": rig.admitter.clock()})
    assert rig.admitter.admit(SLUG, ask()) == {"held": held}

    rig.admitter.clock = lambda: 7_000 + expert_lineage.HOLD_MS
    registry.beat(rig.store.redis, "hive-a", {"heartbeat_at": rig.admitter.clock()})
    assert rig.admitter.admit(SLUG, ask()) == {"held": held}
    assert rig.store.claimant(SLUG, "t1") is None


@pytest.mark.feature("seat-priority-measured-spare-room")
@pytest.mark.parametrize("cap", ["48", "auto"])
def test_a_worker_can_use_spare_measured_room_while_one_expert_waits(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, cap: str
) -> None:
    _lineage_running(rig, monkeypatch, SLUG, "")
    _measured(rig, cap, 2)
    admitted = rig.admitter.admit(SLUG, ask())
    assert admitted is not None and "held" not in admitted
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]
