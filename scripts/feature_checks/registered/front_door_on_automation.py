"""The front door master starts on a hive with no worker places; every other agent, and the workstation, keep the cap."""

from typing import Any
from unittest.mock import Mock, patch

from scripts import seat_priority
from scripts.hive import admission, headroom
from scripts.hive.launch import HiveLaunch, Selection
from scripts.hub.admission import Admission
from scripts.swarm import naming, readiness
from scripts.swarm.capacity import Account
from scripts.swarm.profile_choice import ProfileDecision
from scripts.swarm_v2.runtime.base import SpawnRequest

SLUG, HIVE = "hive-cap-probe", "hive-cap-probe-hive"
READING = {"cpus": 4, "load5": 0.1, "available_mb": 5203, "total_mb": 8192}


def _reserve(_redis: Any, _hive: str, _identity: seat_priority.Request, limit: int, **_kw: Any) -> tuple[bool, int]:
    return limit > 0, 0


def _starts(lane: str, seat: str, hive: str = HIVE, **changes: Any) -> bool:
    launcher = HiveLaunch(Mock(), SLUG, Mock(), Mock())
    profile = ProfileDecision("master", "lane", "master")
    selected = Selection(profile, hive, Account("claude", "probe", "room", 0, None, None), "master-login")
    request = SpawnRequest(Mock(), lane, naming.build("master", "123456", 1), {"id": "probe", "seat": seat})
    with (
        patch("scripts.swarm.commands.hive_id", return_value="controller"),
        patch.object(headroom, "read", return_value={**READING, **changes}),
        patch.object(Admission, "_priority_waits", return_value=()),
        patch.object(seat_priority, "check", return_value=seat_priority.Decision(False, "0 of 0 places")),
        patch.object(launcher, "_hive_limit", return_value=0),
        patch.object(admission, "reserve", side_effect=_reserve),
    ):
        return not launcher.reserve_room(request, selected)


def _check() -> bool:
    front = f"master@{SLUG}"
    others = (("eng", ""), ("expert", ""), ("slave", f"slave@{SLUG}"), ("master", f"master-2@{SLUG}"), ("master", ""))
    return (
        _starts("master", front)
        and not any(_starts(lane, seat) for lane, seat in others)
        and not _starts("master", front, readiness.ROOT)
        and not _starts("master", front, available_mb=100)
        and not _starts("master", front, load5=400.0)
    )


check = _check


if __name__ == "__main__":
    raise SystemExit(0 if check() else 1)
