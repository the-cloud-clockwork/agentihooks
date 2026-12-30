from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import seat_crons
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import Placed
from scripts.swarm_v2 import masters as master_seats
from scripts.swarm_v2 import slave_seats
from scripts.tick.steps import masters
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

SLUG = "sw"
SEAT = "master@sw"
NAME = "sw-master-1"
NOW = 1_800_000_000_000


@pytest.fixture
def store() -> RedisStore:
    result = RedisStore(StoreDouble())
    result.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    result.seats.occupy(SEAT, NAME, NOW - 2)
    return result


def _runtime(live: bool = True) -> Any:
    return SimpleNamespace(
        live_names=lambda: {NAME} if live else set(),
        recover=lambda name: Placed(pane_id="%1", harness="codex", model="gpt-6", effort="high"),
    )


@pytest.mark.parametrize("exit_kind", ["current", "stale", "none"])
@pytest.mark.feature("adopted-master-clears-exit")
def test_a_live_adopted_master_holds_its_seat_and_gets_a_slave_once(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, exit_kind: str
) -> None:
    if exit_kind != "none":
        store.seats.record_exit(NAME, SEAT, "slow start")
    if exit_kind == "stale":
        store.seats.occupy(SEAT, NAME, NOW - 1)
    generation = store.seats.occupant(SEAT).generation
    if exit_kind == "current":
        assert master_seats.held(store.redis, SLUG, store.agents(SLUG)) == {}
    config = store.config(SLUG)
    runtime = _runtime()
    assert masters._recover_master(SLUG, config, store, runtime, NOW) == [f"adopted live master {NAME}"]
    assert master_seats.held(store.redis, SLUG, store.agents(SLUG)) == {SEAT: NAME}
    seated = store.seats.occupant(SEAT).generation
    assert seated == generation + (exit_kind == "current")
    assert not store.seats.left(NAME, SEAT)
    assert masters._recover_master(SLUG, config, store, runtime, NOW + 1) == []
    assert store.seats.occupant(SEAT).generation == seated

    placed: list[str] = []

    def place(
        slug: str, cfg: SwarmConfig, kept: RedisStore, rt: Any, bare: str, master: AgentRecord, at: int
    ) -> tuple[str, bool]:
        placed.append(bare)
        assert master.name == NAME
        return f"placed {bare}", False

    monkeypatch.setattr(slave_seats, "_place", place)
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)
    assert slave_seats.run(SLUG, config, store, runtime, {}, NOW + 2) == ["placed slave"]
    assert placed == ["slave"]
    assert store.seats.occupant(SEAT).generation == seated
    if exit_kind != "none":
        assert int(store.seats.exit_of(NAME)["generation"]) < seated


@pytest.mark.parametrize(("recorded", "live"), [(False, False), (True, False), (True, True)])
@pytest.mark.feature("adopted-master-clears-exit")
def test_an_ended_master_is_not_reseated(store: RedisStore, recorded: bool, live: bool) -> None:
    store.seats.record_exit(NAME, SEAT, "ended")
    if recorded:
        store.put_agent(SLUG, AgentRecord(NAME, "master", "master", state="finished", seat=SEAT))
    generation = store.seats.occupant(SEAT).generation
    assert masters._recover_master(SLUG, store.config(SLUG), store, _runtime(live), NOW) == []
    assert master_seats.held(store.redis, SLUG, store.agents(SLUG)) == {}
    assert store.seats.occupant(SEAT).generation == generation


@pytest.mark.feature("adopted-master-clears-exit")
def test_the_registered_check_detects_a_missing_reseat(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import adopted_master_exit
    from scripts.feature_checks.registered.adopted_master_clears_exit import check

    assert check()
    monkeypatch.setattr(adopted_master_exit._Seats, "left", lambda self, name, seat: False)
    assert not check()
