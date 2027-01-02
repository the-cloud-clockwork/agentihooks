import json
from types import SimpleNamespace

import pytest

from scripts.hive import admission as hive_admission
from scripts.hive import headroom, registry
from scripts.swarm import expert_lineage, lease
from tests.hub.test_admission import SLUG, _lineage_running, ask
from tests.hub.test_admission import rig as rig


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
def test_a_worker_gets_the_last_measured_hive_room_while_an_expert_waits(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], cap: str
) -> None:
    _lineage_running(rig, monkeypatch, SLUG, "")
    _measured(rig, cap, 1)
    admitted = rig.admitter.admit(SLUG, ask())
    assert admitted is not None and "held" not in admitted
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]
    assert "refused:" not in capsys.readouterr().err
    registry.update(rig.store.redis, "hive-a", ["max-agents=2"])
    assert rig.admitter._full("hive-a", 0) == "2 of 2 agents on the hive"


@pytest.mark.feature("hub-admission-expert-room-reserve")
@pytest.mark.parametrize("read", [True, False])
def test_a_waiting_expert_leaves_worker_admission_open_with_spare_or_unknown_room(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, read: bool
) -> None:
    _lineage_running(rig, monkeypatch, SLUG, "")
    _measured(rig, "48", 2)
    if not read:
        rig.store.redis.delete(headroom.key("hive-a"))
    admitted = rig.admitter.admit(SLUG, ask())
    assert admitted is not None and "held" not in admitted
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]


@pytest.mark.feature("hub-admission-expert-room-reserve")
@pytest.mark.parametrize("cap", ["2", "48"])
def test_a_waiting_lineage_reserves_no_worker_room_before_or_after_the_old_limit(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, cap: str
) -> None:
    _lineage_running(rig, monkeypatch, SLUG, "")
    _measured(rig, cap, 1)
    for elapsed in (0, expert_lineage.HOLD_MS - 1, expert_lineage.HOLD_MS):
        rig.admitter.clock = lambda elapsed=elapsed: 7_000 + elapsed
        registry.beat(rig.store.redis, "hive-a", {"heartbeat_at": rig.admitter.clock()})
        assert rig.admitter._full("hive-a", 0) == ""
    admitted = rig.admitter.admit(SLUG, ask())
    assert admitted is not None and "held" not in admitted
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]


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
