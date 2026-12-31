from typing import Any

import pytest

from scripts import seat_priority
from scripts.hive import lanes
from scripts.swarm import dispatch_seat, expert_seat, fresh_proof, swarm_priority

CHECK = "downscale-cap-counts-everyone"


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_the_fresh_check_is_registered_and_passes() -> None:
    assert CHECK in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_the_fresh_check_rejects_excluding_masters_and_slaves(monkeypatch: pytest.MonkeyPatch) -> None:
    works = lanes._works
    monkeypatch.setattr(lanes, "_works", lambda agent: works(agent) and agent.lane not in ("master", "slave"))
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.parametrize("seat", ["dispatch", "expert"])
@pytest.mark.feature("downscale-cap-counts-everyone")
def test_the_fresh_check_rejects_a_missing_seat_guard(monkeypatch: pytest.MonkeyPatch, seat: str) -> None:
    if seat == "dispatch":
        monkeypatch.setattr(dispatch_seat, "_settle", lambda *_: [])
    else:
        monkeypatch.setattr(expert_seat, "_hold", lambda *_: "")
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.parametrize("lost", ["handoff", "expert", "exemption", "unlimited"])
@pytest.mark.feature("downscale-cap-counts-everyone")
def test_the_fresh_check_rejects_lost_priority_or_cap_exceptions(monkeypatch: pytest.MonkeyPatch, lost: str) -> None:
    hold = swarm_priority.hold

    def broken(store: Any, slug: str, request: Any, now_ms: int, *args: Any, **kwargs: Any) -> str:
        if lost == "exemption" and request.lane in ("master", "slave"):
            return "blocked"
        if lost == "unlimited" and store.config(slug).max_agents == 0:
            return "blocked"
        held = hold(store, slug, request, now_ms, *args, **kwargs)
        if lost == "expert" and request.lane != "expert" and not held:
            waits = seat_priority.waiting(store.redis, f"swarm:{slug}")
            if any(wait.request.lane == "expert" for wait in waits):
                return "waiting expert"
        return "" if f"waiting {lost}" in held else held

    monkeypatch.setattr(swarm_priority, "hold", broken)
    assert fresh_proof.CHECKS[CHECK]() is False
