"""An expert on a claude ai login is told to hand off only once that login is closed to its successor."""

from dataclasses import asdict
from typing import Any

import pytest

from scripts.routing import reservation
from scripts.swarm import capacity, quota_handoff
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit


def _warned(
    monkeypatch: pytest.MonkeyPatch, lane: str, route: str, left: float, reserved: str = "", primary: str = ""
) -> bool:
    store: Any = RedisStore(StoreDouble())
    store.create(SwarmConfig("demo", "/repo", 1, 1))
    name = {"expert": "expert@a1b2c3-0001", "eng": "engineer@a1b2c3-0001", "master": "master@a1b2c3-0001"}[lane]
    seat = f"{lane}-2@demo"
    store.put_agent(
        "demo", AgentRecord(name, lane, "t", harness="claude", account="third", seat=seat, route_kind=route)
    )
    row = capacity.Account("claude", "third", "OPEN", 1, None, left, 6, reserved=reserved)
    monkeypatch.setattr(capacity, "read", lambda *_: {"accounts": [asdict(row)]})
    monkeypatch.setattr(reservation, "primary_login", lambda: primary)
    monkeypatch.setattr(reservation, "master_leaves", lambda: 97.0)
    monkeypatch.setattr(reservation, "master_week_floor", lambda environ: 15.0)
    return bool(quota_handoff.warn("demo", store, {}))


@pytest.mark.feature("seat-class-login-warning")
@pytest.mark.parametrize("route", ["master-login", "interactive"])
@pytest.mark.parametrize(("left", "warned"), [(16.0, False), (10.0, False), (3.5, False), (3.0, True)])
def test_an_expert_on_a_login_is_warned_at_the_line_that_login_closes(
    monkeypatch: pytest.MonkeyPatch, route: str, left: float, warned: bool
) -> None:
    assert _warned(monkeypatch, "expert", route, left) is warned


@pytest.mark.feature("seat-class-login-warning")
def test_the_hold_of_a_live_master_warns_a_worker_and_not_an_expert_on_that_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = "reserved for 1 live master"
    assert not _warned(monkeypatch, "expert", "master-login", 41.0, held)
    assert _warned(monkeypatch, "expert", "subscription", 41.0, held)
    assert _warned(monkeypatch, "eng", "subscription", 41.0, held)


@pytest.mark.feature("seat-class-login-warning")
@pytest.mark.parametrize(("left", "warned"), [(16.0, False), (15.0, True)])
def test_the_primary_login_warns_at_its_own_floor(monkeypatch: pytest.MonkeyPatch, left: float, warned: bool) -> None:
    assert _warned(monkeypatch, "expert", "master-login", left, primary="third") is warned


@pytest.mark.feature("seat-class-login-warning")
@pytest.mark.parametrize(
    ("lane", "route"), [("eng", "subscription"), ("expert", "subscription"), ("master", "master-login")]
)
def test_a_worker_and_a_numbered_master_keep_the_ten_percent_line(
    monkeypatch: pytest.MonkeyPatch, lane: str, route: str
) -> None:
    assert not _warned(monkeypatch, lane, route, 11.0)
    assert _warned(monkeypatch, lane, route, 10.0)
