import json

import pytest

from scripts import terminate_agent
from scripts.hive import registry, reports
from scripts.swarm import master_critical, master_fallback
from scripts.swarm.runtime import HerdrRuntime
from tests.swarm.test_master_critical import (
    CRITICAL_AT,
    ENV,
    MINUTE,
    Forced,
    Watched,
    critical,
    front_door,
    watched,  # noqa: F401
)
from tests.swarm.test_tick import store  # noqa: F401

pytestmark = pytest.mark.unit
HIVE = "remote-hive"


@pytest.fixture
def hive_master(watched: Watched, monkeypatch: pytest.MonkeyPatch) -> Watched:  # noqa: F811
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    runtime = HerdrRuntime()
    monkeypatch.setattr(runtime, "_managed_agents", dict)
    watched.herdr = runtime
    watched.store.redis.sadd(registry.INDEX, HIVE)
    return watched


@pytest.mark.feature("master-fallback-hive-master")
def test_a_hive_master_clears_critical_seat_alerts_without_a_replacement(
    hive_master: Watched, capsys: pytest.CaptureFixture[str]
) -> None:
    held = hive_master
    critical(held.store, Forced(), held.seats)
    name = front_door(held.store)
    held.store.redis.set(reports.key(HIVE), json.dumps({"names": [name]}))
    held.at = CRITICAL_AT + 5 * MINUTE
    held.state.write_text('{"sw": 0}')

    master_fallback.pass_once(ENV, held.state)

    cleared = f"Swarm sw is out of critical mode: master {name} bound the front door seat."
    assert capsys.readouterr().out.splitlines() == [cleared, "closed the seat alert seat-1 of swarm sw"]
    assert master_critical.read(held.store, "sw") == {}
    assert held.seats.closed == [("seat-1", cleared)]
    assert held.alerts.cleared == ["alert-1"]
    assert held.forced == []
    assert held.started == []
    assert master_fallback.load(held.state) == {}
    assert master_fallback.master_live(held.store, "sw", held.herdr.live_names()) is True


@pytest.mark.feature("master-fallback-hive-master")
def test_a_hive_master_resets_the_ordinary_fallback_outage(hive_master: Watched) -> None:
    held = hive_master
    name = front_door(held.store)
    held.store.redis.set(reports.key(HIVE), json.dumps({"names": [name]}))
    held.at = CRITICAL_AT
    held.state.write_text('{"sw": 0}')

    master_fallback.pass_once(ENV, held.state)

    assert master_fallback.load(held.state) == {}
    assert master_critical.read(held.store, "sw") == {}
    assert held.forced == []
    assert held.started == []
    assert master_fallback.master_live(held.store, "sw", held.herdr.live_names()) is True


@pytest.mark.feature("master-fallback-hive-master")
def test_a_master_without_a_hive_report_or_local_presence_still_turns_critical(
    hive_master: Watched, capsys: pytest.CaptureFixture[str]
) -> None:
    held = hive_master
    front_door(held.store)
    master_fallback.pass_once(ENV, held.state)
    held.at = CRITICAL_AT

    master_fallback.pass_once(ENV, held.state)

    assert master_critical.active(held.store, "sw") is True
    assert held.forced == [("sw", CRITICAL_AT)]
    assert held.started == []
    assert held.seats.closed == []
    assert len(held.seats.raised) == 1
    assert "raised the seat alert of swarm sw" in capsys.readouterr().out
    assert master_fallback.master_live(held.store, "sw", held.herdr.live_names()) is False
