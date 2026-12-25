"""The reactors run on the hub whose machine is clearly busier, so the hub on the calmer one answers the claims."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hub import lease, registry, runner

pytestmark = pytest.mark.unit

TTL_MS = 15_000
MINUTE_MS = 60_000
CALM, BUSY = 0.2, 0.6


class Clock:
    def __init__(self) -> None:
        self.now = 100_000

    def __call__(self) -> int:
        return self.now


class Hub:
    """One hub pod on a machine of a given load: its loop and its word on where the loops belong."""

    def __init__(
        self, bus: Bus, name: str, load: float | None, clock: Clock, poll: Callable[[Callable[[], bool]], None]
    ) -> None:
        from scripts.hub.loop_home import LoopHome

        self.load = load
        self.home = LoopHome(bus, name, TTL_MS, clock, load=lambda: self.load)
        loop = registry.Reactor("timers", "swarm.*.deadline.*", lambda _: None, singleton=True, poll=poll)
        self.runner = runner.HubRunner(
            bus, registry.Registry([loop]), name, clock=clock, lease_ttl_ms=TTL_MS, elsewhere=self.home.elsewhere
        )

    def turn(self) -> None:
        """Five seconds of this hub: it compares the machines, renews what it holds and serves one round."""
        self.home.settle()
        self.runner.renew()
        self.runner.run_once(timeout_ms=0)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def bus(clock: Clock) -> Bus:
    return cast(Bus, open_bus(BusConfig(), clock=clock))


@pytest.fixture
def make(bus: Bus, clock: Clock) -> Callable[..., Hub]:
    def made(name: str, load: float | None, poll: Callable[[Callable[[], bool]], None] = lambda _: None) -> Hub:
        return Hub(bus, name, load, clock, poll)

    return made


def holder(bus: Bus, clock: Clock) -> str:
    found = lease.read(bus.state(lease.BUCKET), "reactor.timers")
    return found.holder if found and found.expires_ms > clock.now else ""


def turns(clock: Clock, count: int, *hubs: Hub) -> None:
    for _ in range(count):
        for hub in hubs:
            hub.turn()
        clock.now += 5_000


@pytest.mark.feature("hub-loops-on-busier-machine")
def test_the_loops_move_to_the_hub_on_the_clearly_busier_machine_and_stay_there(
    bus: Bus, clock: Clock, make: Callable[..., Hub], capsys: pytest.CaptureFixture[str]
) -> None:
    calm = make("calm", CALM)
    turns(clock, 1, calm)
    assert holder(bus, clock) == "calm"
    busy = make("busy", BUSY)

    turns(clock, 4, calm, busy)

    assert holder(bus, clock) == "busy"
    assert (calm.runner.at_work, busy.runner.at_work) == (False, True)
    printed = capsys.readouterr().out
    assert printed.count("timers: lease left by calm to busy") == 1
    assert "lost" not in printed
    turns(clock, 200, calm, busy)
    assert capsys.readouterr().out == ""


@pytest.mark.feature("hub-loops-on-busier-machine")
@pytest.mark.parametrize("other", [CALM, CALM + 0.1, None])
@pytest.mark.parametrize("own", [CALM, None])
def test_the_loops_stay_where_they_are_beside_a_machine_that_is_not_clearly_busier(
    bus: Bus, clock: Clock, make: Callable[..., Hub], own: float | None, other: float | None
) -> None:
    first, second = make("first", own), make("second", other)

    turns(clock, 5, first, second)

    assert holder(bus, clock) == "first"


@pytest.mark.feature("hub-loops-on-busier-machine")
@pytest.mark.parametrize("gone", ["leaving", "silent"])
def test_the_other_hub_takes_the_loops_at_once_when_the_preferred_one_is_gone(
    bus: Bus, clock: Clock, make: Callable[..., Hub], gone: str
) -> None:
    calm, busy = make("calm", CALM), make("busy", BUSY)
    turns(clock, 3, busy, calm)
    assert holder(bus, clock) == "busy"
    if gone == "leaving":
        busy.runner.stop()
    else:
        clock.now += TTL_MS

    calm.turn()

    for _ in range(6):
        assert holder(bus, clock) == "calm"
        turns(clock, 1, calm)


@pytest.mark.feature("hub-loops-on-busier-machine")
def test_a_hub_alone_or_beside_one_not_ready_yet_runs_the_loops(
    bus: Bus, clock: Clock, make: Callable[..., Hub]
) -> None:
    calm = make("calm", CALM)
    make("starting", BUSY)

    turns(clock, 5, calm)

    assert holder(bus, clock) == "calm"


@pytest.mark.feature("hub-loops-on-busier-machine")
def test_a_loop_the_preferred_hub_does_not_take_is_taken_back_and_left_again_only_after_ten_minutes(
    bus: Bus, clock: Clock, make: Callable[..., Hub], capsys: pytest.CaptureFixture[str]
) -> None:
    calm, stuck = make("calm", CALM), make("stuck", BUSY)
    turns(clock, 1, calm)
    stuck.home.settle()
    held: list[str] = []
    for _ in range(24):
        stuck.home.settle()
        calm.turn()
        held.append(holder(bus, clock))
        clock.now += 5_000

    assert held == ["calm"] * 2 + [""] * 3 + ["calm"] * 19
    clock.now += 8 * MINUTE_MS
    capsys.readouterr()
    stuck.home.settle()
    calm.turn()
    assert holder(bus, clock) == "calm"
    clock.now += MINUTE_MS
    stuck.home.settle()
    calm.turn()
    assert "timers: lease left by calm to stuck" in capsys.readouterr().out


@pytest.mark.feature("hub-loops-on-busier-machine")
def test_a_round_at_work_keeps_its_lease_until_it_ends(bus: Bus, clock: Clock, make: Callable[..., Hub]) -> None:
    kept: list[tuple[bool, str]] = []
    others: list[Hub] = []

    def poll(guard: Callable[[], bool]) -> None:
        if others:
            others[0].turn()
            hubs[0].home.settle()
            kept.append((guard(), holder(bus, clock)))

    hubs = [make("calm", CALM, poll)]
    turns(clock, 4, *hubs)
    others.append(make("busy", BUSY))
    hubs[0].runner.run_once(timeout_ms=0)

    assert kept == [(True, "calm")]
    assert hubs[0].runner.run_once(timeout_ms=0) == {"timers": ["standby"]}
    assert len(kept) == 1


@pytest.mark.feature("hub-loops-on-busier-machine")
def test_the_load_is_the_share_of_five_minutes_a_task_waited_for_a_processor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hub import loop_home

    told = tmp_path / "cpu"
    monkeypatch.setattr(loop_home, "PRESSURE", told)
    assert loop_home.pressure() is None
    told.write_text("")
    assert loop_home.pressure() is None
    told.write_text(
        "some avg10=30.81 avg60=21.27 avg300=15.50 total=46036665842\nfull avg10=0.00 avg60=0.00 avg300=1.00 total=0\n"
    )
    assert loop_home.pressure() == pytest.approx(0.155)


@pytest.mark.feature("hub-loops-on-busier-machine")
def test_a_running_hub_tells_its_load_every_five_seconds_and_a_failure_leaves_a_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hub import loop_home
    from tests.hub.test_free_hub import Silent
    from tests.hub.test_runner import HeldInterval, Stop

    opened = open_bus(BusConfig())
    told: list[dict[str, Any]] = []
    built: list[Any] = []
    init = runner.HubRunner.__init__

    def kept(self: runner.HubRunner, *args: Any, **options: Any) -> None:
        built.append(options["elsewhere"])
        init(self, *args, **options)

    def settle_all() -> None:
        for each in HeldInterval.built:
            if each.every == 5.0:
                each.callback()

    def run_once(_: runner.HubRunner) -> None:
        settle_all()
        entry = opened.state(lease.BUCKET).get("loops")
        assert entry is not None
        told.append(json.loads(entry.value))
        monkeypatch.setattr(loop_home.LoopHome, "settle", refused)
        settle_all()
        raise Stop

    def refused(_: Any) -> None:
        raise TimeoutError("the bus did not answer")

    HeldInterval.built = []
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.setenv("HOSTNAME", "hub-0")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(loop_home, "pressure", lambda: 0.4)
    monkeypatch.setattr(runner, "open_bus", lambda config: opened)
    monkeypatch.setattr(runner, "Admission", lambda source: cast(Any, Silent()))
    monkeypatch.setattr(runner.readiness, "Source", object)
    monkeypatch.setattr(runner.registry, "configured", lambda bus, source=None: registry.Registry([]))
    monkeypatch.setattr(runner.lab_records, "provision", lambda bus, replicas: None)
    monkeypatch.setattr(runner, "Interval", HeldInterval)
    monkeypatch.setattr(runner.HubRunner, "__init__", kept)
    monkeypatch.setattr(runner.HubRunner, "run_once", run_once)
    with pytest.raises(Stop):
        runner.main(["run"])

    assert [(each["holder"], each["load"]) for each in told] == [("hub-0", 0.4)]
    assert isinstance(built[0].__self__, loop_home.LoopHome)
    assert capsys.readouterr().err.count("hub: the loads of the machines are not compared") == 1
