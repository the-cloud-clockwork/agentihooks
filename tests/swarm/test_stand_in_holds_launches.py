"""While a stand in acts, a front door starts only on its home hive and only while that hive beats."""

from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import placement
from scripts.swarm import (
    controller,
    lease,
    master_critical,
    master_fallback,
    master_launch,
    master_move,
    master_tick_launch,
)
from scripts.swarm.health import night_watch
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmError
from scripts.swarm.tick import MASTER_DOWN
from scripts.swarm_v2 import masters, slave_seats, stand_in
from scripts.tick.steps import masters as master_steps
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_master_hive_list import front_door, listed, root, vm_with_master_swarms
from tests.swarm.test_master_critical import MINUTE, Watched
from tests.swarm.test_master_critical import watched as watched
from tests.swarm.test_master_hive_failover import NOW, SILENT, hive, seated
from tests.swarm.test_tick import FakeRuntime, store, tasks  # noqa: F401

pytestmark = pytest.mark.unit

FRONT, SECOND = "master@sw", "master-2@sw"
HELD = f"no listed master hive takes the front door: {SECOND} stands in for it while hive root is silent"
OFF_HOME = "no listed master hive is this host: spare is not root"
SECOND_NAME = "master@a1b2c3-0002"
START_LAUNCH = master_tick_launch.start
SILENT_MINUTES = (10, 11, 12, 13, 15, 20, 21, 25, 30, 31, 35, 40, 41, 45, 50, 55, 60, 61, 65, 70)


def acting(swarm: RedisStore, now: int = NOW, slug: str = "sw") -> None:
    """Master two stands in on hive spare for the front door of the silent hive root."""
    to = stand_in.Candidate(f"master-2@{slug}", "spare")
    assert stand_in.open_record(swarm.redis, slug, stand_in.current(swarm.redis, slug).epoch, to, "root", "gone", now)


def second_master(swarm: RedisStore, runtime: Any) -> None:
    masters.MasterSeats(swarm.redis).set_count("sw", 2)
    swarm.put_agent("sw", AgentRecord(SECOND_NAME, MASTER, "master-2", state="working", seat=SECOND))
    swarm.seats.occupy(SECOND, SECOND_NAME, 1)
    runtime.live.add(SECOND_NAME)


def on_host(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: host)


def never_asked(question: str) -> str:
    raise AssertionError(f"master up asked {question}")


def typed(monkeypatch: pytest.MonkeyPatch, by_operator: bool) -> None:
    monkeypatch.setattr(master_launch, "_typed", lambda _store: by_operator)


def reason(chosen: Any) -> str:
    assert isinstance(chosen, placement.Wait)
    return chosen.reason


@pytest.fixture
def held(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> RedisStore:  # noqa: F811
    """A swarm on hive spare whose home hive root is silent while master two stands in."""
    hive(store, "root", SILENT)
    hive(store, "spare")
    on_host(monkeypatch, "spare")
    acting(store)
    return store


@pytest.mark.feature("stand-in-holds-launches")
@pytest.mark.parametrize("order", [[], ["root", "spare"], ["spare"]])
def test_the_home_hive_is_the_whole_list_for_the_front_door_only(store: RedisStore, order: list[str]) -> None:  # noqa: F811
    from scripts.hive.launch import loaded_hives

    home = placement.Home("root", SECOND)
    hive(store, "root", SILENT)
    hive(store, "spare")
    hives = loaded_hives(store)
    assert placement.master_hosts(hives, order, NOW, True, home) == placement.Wait(HELD, MASTER)
    assert placement.master_home_refusal(hives, order, "spare", NOW, True, home) == HELD
    today = placement.master_hosts(hives, order, NOW, False)
    assert placement.master_hosts(hives, order, NOW, False, home) == today
    hive(store, "root")
    hives = loaded_hives(store)
    chosen = placement.master_hosts(hives, order, NOW, True, home)
    assert not isinstance(chosen, placement.Wait)
    assert [row["id"] for row in chosen] == ["root"]
    assert placement.master_home_refusal(hives, order, "spare", NOW, True, home) == OFF_HOME
    assert placement.master_home_refusal(hives, order, "root", NOW, True, home) == ""


@pytest.mark.feature("stand-in-holds-launches")
def test_a_held_front_door_waits_for_room_and_never_counts_as_a_failed_launch() -> None:
    from scripts.swarm.seat_spawn import room_refused
    from scripts.swarm.tick import SpawnError

    assert room_refused(SpawnError(HELD, "unavailable"))


@pytest.mark.feature("stand-in-holds-launches")
@pytest.mark.parametrize("forced", [False, True])
def test_the_hive_launcher_places_the_front_door_only_on_its_beating_home(setup: Any, forced: bool) -> None:
    task = {**front_door(setup), **({"forced": True} if forced else {})}
    config = listed(setup, "root", "vm")
    vm_with_master_swarms(setup)
    root(setup, heartbeat_at=1)
    assert setup.launcher.select(config, MASTER, task).hive == "vm"
    acting(setup.store, slug="fixture")
    assert "master-2@fixture stands in for it while hive root is silent" in reason(
        setup.launcher.select(config, MASTER, task)
    )
    assert "stands in for it" in reason(setup.launcher.select(setup.config, MASTER, task))
    root(setup)
    assert setup.launcher.select(listed(setup, "vm", "root"), MASTER, task).hive == "root"


@pytest.mark.feature("stand-in-holds-launches")
def test_the_hive_launcher_leaves_the_other_seats_and_the_slaves_where_they_go_today(setup: Any) -> None:
    front_door(setup)
    vm_with_master_swarms(setup)
    root(setup, heartbeat_at=1)
    acting(setup.store, slug="fixture")
    config, now = listed(setup, "root", "vm"), lease.now_ms(setup.store)
    for lane, task in (
        (MASTER, {"id": "master-3", "seat": "master-3@fixture"}),
        ("slave", {"id": "slave-2", "hive": "vm"}),
    ):
        hosts, waiting = setup.launcher._placeable(config, lane, task, now)
        assert (waiting, [row["id"] for row in hosts]) == (None, ["vm"])


@pytest.mark.feature("stand-in-holds-launches")
@pytest.mark.parametrize("task", [{}, {"forced": True}])
def test_a_local_controller_refuses_the_front_door_with_no_master_hive_list(
    setup: Any, monkeypatch: pytest.MonkeyPatch, task: dict[str, Any]
) -> None:
    from scripts.swarm.tick import SpawnError

    root(setup, heartbeat_at=1)
    on_host(monkeypatch, "vm")
    fenced = controller.FencedRuntime(setup.store, "fixture", setup.held, setup.herdr, "local")
    assert fenced.placement_refusal(MASTER, task) == ""
    acting(setup.store, slug="fixture")
    assert "stands in for it while hive root is silent" in fenced.placement_refusal(MASTER, task)
    with pytest.raises(SpawnError, match="stands in for it"):
        fenced.spawn(setup.config, MASTER, "master-1", task)
    setup.herdr.spawn.assert_not_called()
    assert fenced.placement_refusal(MASTER, {"id": "master-3", "seat": "master-3@fixture"}) == ""
    root(setup)
    assert fenced.placement_refusal(MASTER, task) == "no listed master hive is this host: vm is not root"
    on_host(monkeypatch, "root")
    assert fenced.placement_refusal(MASTER, task) == ""


@pytest.mark.feature("stand-in-holds-launches")
def test_a_move_and_a_drain_send_the_front_door_nowhere_but_home(held: RedisStore) -> None:
    front, config = seated(held, on="root"), held.config("sw")
    assert reason(master_move.target(held, config, front, NOW)) == HELD
    assert master_move.refuge(held, config, front, NOW) == ""
    hive(held, "root", login="one")
    assert master_move.target(held, config, front, NOW) == "root"
    assert master_move.refuge(held, config, front, NOW) == ""


@pytest.mark.feature("stand-in-holds-launches")
@pytest.mark.parametrize("choice", [master_launch.NEW, master_launch.REPLACE, master_launch.FORCED])
@pytest.mark.parametrize("order", [[], ["root", "spare"]])
def test_no_automatic_master_up_starts_a_front_door_or_ends_the_stand_in(
    held: RedisStore, monkeypatch: pytest.MonkeyPatch, choice: str, order: list[str]
) -> None:
    held.update("sw", master_hives=order)
    typed(monkeypatch, False)
    runtime = FakeRuntime()
    second_master(held, runtime)
    before = stand_in.current(held.redis, "sw")
    with pytest.raises(SwarmError, match=f"^{HELD}; only the operator"):
        master_launch.up(held, "sw", runtime, NOW, choice, never_asked, print)
    assert runtime.masters == []
    assert stand_in.current(held.redis, "sw") == before


@pytest.mark.feature("stand-in-holds-launches")
def test_the_last_front_door_is_not_brought_back_away_from_home(
    held: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    last = AgentRecord("master@a1b2c3-0001", MASTER, MASTER, harness="claude", seat=FRONT, started_at=5)
    resumed: list[str] = []
    monkeypatch.setattr(master_launch, "_previous", lambda *_: SimpleNamespace(agent=last))
    monkeypatch.setattr(master_launch, "_why", lambda *_: "")
    monkeypatch.setattr(master_launch, "_resume", lambda *_: resumed.append(last.name))
    with pytest.raises(SwarmError, match=f"^{HELD}"):
        master_launch.up(held, "sw", FakeRuntime(), NOW, master_launch.LAST, never_asked, print)
    assert resumed == []


@pytest.mark.feature("stand-in-holds-launches")
@pytest.mark.parametrize("home_beat", [SILENT, NOW])
def test_the_replace_order_the_operator_types_ends_the_stand_in_and_launches_here(
    held: RedisStore, monkeypatch: pytest.MonkeyPatch, home_beat: int
) -> None:
    from scripts.swarm import master_lock

    hive(held, "root", home_beat)
    typed(monkeypatch, True)
    runtime, locked = FakeRuntime(), []
    second_master(held, runtime)
    closing = stand_in.close_record

    def close(*args: Any) -> bool:
        locked.append(held.redis.exists(master_lock.key(held, "sw")))
        return closing(*args)

    monkeypatch.setattr(stand_in, "close_record", close)
    launched = master_launch.up(held, "sw", runtime, NOW, master_launch.REPLACE, never_asked, print)
    assert [name for name, _ in runtime.masters] == [launched.master]
    assert locked == [1]
    assert stand_in.acting_seat(held.redis, "sw") == FRONT
    assert SECOND_NAME in runtime.live


@pytest.mark.feature("stand-in-holds-launches")
def test_the_operators_replace_on_a_host_the_list_refuses_keeps_the_stand_in(
    held: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    hive(held, "vm")
    held.update("sw", master_hives=["root", "vm"])
    typed(monkeypatch, True)
    with pytest.raises(SwarmError, match="^no listed master hive is this host: spare is not vm$"):
        master_launch.up(held, "sw", FakeRuntime(), NOW, master_launch.REPLACE, never_asked, print)
    assert stand_in.acting_seat(held.redis, "sw") == SECOND


@pytest.mark.feature("stand-in-holds-launches")
def test_a_replace_on_the_beating_home_leaves_the_record_to_the_give_back(
    held: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    hive(held, "root")
    on_host(monkeypatch, "root")
    typed(monkeypatch, True)
    runtime = FakeRuntime()
    master_launch.up(held, "sw", runtime, NOW, master_launch.REPLACE, never_asked, print)
    assert len(runtime.masters) == 1
    assert stand_in.acting_seat(held.redis, "sw") == SECOND


@pytest.mark.feature("stand-in-holds-launches")
def test_only_an_operator_at_a_terminal_types_an_order(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from scripts.gates.base import Who

    asking = [Who()]
    monkeypatch.setattr(Who, "from_env", classmethod(lambda cls, environ=None: asking[-1]))
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    monkeypatch.setattr(master_launch, "TERMINAL", tmp_path / "tty")
    assert not master_launch._typed(store)
    (tmp_path / "tty").touch()
    assert master_launch._typed(store)
    asking.append(Who(name="engineer@a1b2c3-0009", swarm="sw"))
    assert not master_launch._typed(store)


@pytest.mark.feature("stand-in-holds-launches")
def test_the_fallback_counts_the_live_stand_in_as_a_live_master(held: RedisStore) -> None:
    runtime, started, down = FakeRuntime(), list[str](), dict[str, int]()
    second_master(held, runtime)
    environ = {master_fallback.SWARMS: "sw"}

    def launch(slug: str) -> int:
        started.append(slug)
        return 1

    for minute in range(61):
        at = NOW + minute * MINUTE
        assert master_fallback.check(held, environ, runtime.live_names, at, down, launch) == []
    assert started == []


@pytest.mark.feature("stand-in-holds-launches")
def test_the_night_watch_counts_only_a_live_acting_stand_in_as_a_held_seat(store: RedisStore) -> None:  # noqa: F811
    runtime = FakeRuntime()
    second_master(store, runtime)
    watch = night_watch.Watch(store, "sw", tasks(), runtime, {"tasks": []}, NOW, False, list)
    assert not night_watch._seat_held(watch)
    acting(store)
    assert night_watch._seat_held(watch)
    runtime.live.clear()
    assert not night_watch._seat_held(watch)


@pytest.mark.feature("stand-in-holds-launches")
def test_the_tick_launch_starts_no_process_and_says_why(held: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    popen = Mock(side_effect=AssertionError("a launch process started"))
    monkeypatch.setattr(master_tick_launch.subprocess, "Popen", popen)
    for forced in (False, True):
        found = START_LAUNCH("sw", held.config("sw"), held, FakeRuntime(), NOW, forced=forced)
        assert found == [HELD]
    assert not master_tick_launch.pending(held, "sw")


@pytest.mark.feature("stand-in-holds-launches")
def test_the_tick_watch_repair_drops_and_starts_nothing(held: RedisStore) -> None:
    front, runtime = seated(held, on="root"), FakeRuntime()
    config = held.config("sw")
    drop = Mock()
    assert master_steps._respawn_front("sw", config, held, runtime, NOW, drop) == [HELD]
    drop.assert_not_called()
    assert front.name in {agent.name for agent in held.agents("sw")}
    held.drop_agent("sw", front.name)
    for forced in (False, True):
        assert master_steps._master("sw", config, held, runtime, NOW, forced=forced) == [HELD]
    assert runtime.masters == []


@pytest.mark.feature("stand-in-holds-launches")
def test_a_revive_of_the_front_door_spends_no_respawn_while_another_seat_revives(held: RedisStore) -> None:
    respawn = Mock(return_value=["spawned"])
    assert slave_seats.revive(held, "sw", MASTER, NOW, respawn) == [HELD]
    respawn.assert_not_called()
    assert night_watch.recent_respawns(night_watch.read(held, "sw"), MASTER, NOW) == []
    assert slave_seats.revive(held, "sw", "master-3", NOW, respawn) == ["spawned"]
    hive(held, "root")
    assert slave_seats.revive(held, "sw", MASTER, NOW, respawn) == ["spawned"]


@pytest.mark.feature("stand-in-holds-launches")
def test_the_master_down_step_tells_the_operator_nothing(held: RedisStore) -> None:
    from scripts.inbox.store import InboxStore
    from scripts.swarm import tick

    InboxStore(held.redis, keep_seat=True).send("operator", FRONT, "how far along")
    ledger = tasks()
    box = {"slug": "sw", "config": held.config("sw"), "store": held, "ledger": ledger, "runtime": FakeRuntime()}
    box["now_ms"] = NOW
    [said] = master_steps._master_down_step(tick, box.__getitem__)
    assert said.startswith(f"{SECOND} acts as front door")
    assert ledger.notes == []
    stand_in.close_record(held.redis, "sw", 1, NOW)
    assert "told the operator" in master_steps._master_down_step(tick, box.__getitem__)[0]


@pytest.mark.feature("stand-in-holds-launches")
def test_no_session_takes_the_front_seat_away_from_home(held: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import take_master

    monkeypatch.setattr(take_master, "agent_pid", Mock(side_effect=AssertionError("the session was read")))
    for beat, refused in ((SILENT, HELD), (NOW, OFF_HOME)):
        hive(held, "root", beat)
        with pytest.raises(SwarmError, match=f"^{refused}"):
            take_master.take(held, "sw", "master@a1b2c3-0009", FakeRuntime(), NOW, True)
    assert held.agents("sw") == []


@pytest.mark.feature("stand-in-holds-launches")
def test_a_restore_reopens_the_front_door_only_on_its_beating_home(
    held: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import resume

    front, second = seated(held, on="root"), seated(held, "master-2", on="spare")
    assert resume.front_hold(held, "sw", front, NOW) == HELD
    assert resume.front_hold(held, "sw", second, NOW) == ""
    hive(held, "root")
    assert resume.front_hold(held, "sw", front, NOW) == OFF_HOME
    on_host(monkeypatch, "root")
    assert resume.front_hold(held, "sw", front, NOW) == ""


@pytest.mark.feature("stand-in-holds-launches")
def test_sixty_silent_minutes_bring_no_launch_and_no_alert_and_the_return_brings_one(watched: Watched) -> None:
    watches = [limit / MINUTE for limit in (night_watch.SEAT_MS, night_watch.SPAWN_MS, night_watch.RESPAWN_WINDOW_MS)]
    limits = [*watches, master_critical.DEFAULT_MINUTES, master_fallback.DEFAULT_MINUTES]
    assert {start + limit for limit in limits for start in (0, SILENT_MINUTES[0])} <= set(SILENT_MINUTES)
    assert max(after - before for before, after in pairwise(SILENT_MINUTES)) * MINUTE <= night_watch.GAP_MS
    swarm, runtime = watched.store, FakeRuntime()
    watched.herdr = runtime
    second_master(swarm, runtime)
    hive(swarm, "root", 1)
    acting(swarm, 1)
    for minute in SILENT_MINUTES:
        hive(swarm, "spare", 1_000 + minute * MINUTE)
        watched.passes([minute])
    assert runtime.masters == []
    assert (watched.forced, watched.started) == ([], [])
    assert watched.seats.raised == []
    assert [text for source, text in getattr(watched.ledger, "alerts", []) if source == night_watch.SEAT] == []
    assert not [note for note in watched.ledger.notes if note.startswith(MASTER_DOWN)]
    for minute in range(71, 75):
        for name in ("root", "spare"):
            hive(swarm, name, 1_000 + minute * MINUTE)
        watched.passes([minute])
    assert len(runtime.masters) == 1
    assert (watched.forced, watched.started) == ([], [])


@pytest.mark.feature("stand-in-holds-launches")
def test_a_wait_of_the_held_front_door_raises_no_finding_and_one_of_another_seat_does(held: RedisStore) -> None:
    from scripts.hive import master_hive_findings, placement_waits

    held.update("sw", master_hives=["root"])
    config = held.config("sw")
    placement_waits.observe(held, "sw", MASTER, MASTER, "no listed master hive is live: root", NOW - 9)
    assert master_hive_findings.findings(held, "sw", config, NOW) == []
    placement_waits.observe(held, "sw", MASTER, "master-3", "no listed master hive is live: root", NOW - 5)
    [found] = master_hive_findings.findings(held, "sw", config, NOW)
    assert found.measure == 5
    hive(held, "root")
    [found] = master_hive_findings.findings(held, "sw", config, NOW)
    assert (found.subject, found.measure) == ("root", 9)


@pytest.mark.feature("stand-in-holds-launches")
def test_with_no_record_open_the_front_door_starts_as_today(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive.launch import loaded_hives

    hive(store, "root", SILENT)
    hive(store, "spare")
    on_host(monkeypatch, "spare")
    hives, runtime = loaded_hives(store), FakeRuntime()
    assert placement.master_hosts(hives, [], NOW) == hives
    assert placement.master_home_refusal(hives, ["root", "spare"], "spare", NOW) == ""
    master_launch.up(store, "sw", runtime, NOW, master_launch.NEW, never_asked, print)
    assert len(runtime.masters) == 1
