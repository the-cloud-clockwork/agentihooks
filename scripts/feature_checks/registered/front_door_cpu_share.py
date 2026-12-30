from typing import Any
from unittest.mock import Mock, patch

from scripts import seat_priority
from scripts.hive import admission, headroom
from scripts.hive.launch import HiveLaunch, Selection
from scripts.hub.admission import Admission
from scripts.swarm import naming
from scripts.swarm.capacity import Account
from scripts.swarm.profile_choice import ProfileDecision
from scripts.swarm_v2.runtime.base import SpawnRequest


def _refused(lane: str, seat: str, **changes: Any) -> str:
    slug, hive = "cpu-share-probe", "cpu-share-probe-hive"
    launcher = HiveLaunch(Mock(), slug, Mock(), Mock())
    profile = ProfileDecision("master", "lane", "master")
    selected = Selection(profile, hive, Account("claude", "probe", "room", 0, None, None), "subscription")
    request = SpawnRequest(Mock(), lane, naming.build("master", "123456", 1), {"id": "probe", "seat": seat})
    reading = {
        "cpus": 16,
        "load5": 14.3,
        "used_cpus": 9.76,
        "used_cpus5": 9.76,
        "available_mb": 60 * 1024,
        "total_mb": 64 * 1024,
        **changes,
    }

    def limit_room(_request: SpawnRequest, _selected: Selection, _reading: Any, limit: int) -> int:
        return limit

    def reserve_room(
        _redis: Any, _hive: str, _identity: seat_priority.Request, limit: int, **_kw: Any
    ) -> tuple[bool, int]:
        return limit > 0, 0

    with (
        patch.object(headroom, "read", return_value=reading),
        patch.object(Admission, "_priority_waits", return_value=()),
        patch.object(seat_priority, "check", return_value=seat_priority.Decision(True)),
        patch.object(launcher, "_hive_limit", side_effect=limit_room),
        patch.object(admission, "reserve", side_effect=reserve_room),
    ):
        return launcher.reserve_room(request, selected)


def _check() -> bool:
    front = "master@cpu-share-probe"
    return (
        not _refused("master", front)
        and not _refused("master", "")
        and "40 percent swarm share" in _refused("eng", "")
        and "40 percent swarm share" in _refused("expert", "")
        and "40 percent swarm share" in _refused("master", "master-2@cpu-share-probe")
        and "ram" in _refused("master", front, available_mb=100)
        and "cpu" in _refused("master", front, used_cpus=16.0, used_cpus5=16.0, load5=16.0)
    )


check = _check


if __name__ == "__main__":
    raise SystemExit(0 if check() else 1)
