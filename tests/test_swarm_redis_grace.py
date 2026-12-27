"""Tests for the Redis grace window that keeps the controller alive through a short Redis restart."""

import sys
import textwrap
import time
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest
import yaml

from scripts import install
from scripts.swarm import controller, controller_probes, lease, redis_grace
from scripts.swarm.replica import REPLICA_ENV
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError, Unreachable

pytestmark = pytest.mark.unit


class StopLoop(Exception):
    pass


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


STORE = cast(RedisStore, None)
PROOF = ModuleType("proof_swarm")


def refused() -> None:
    raise Unreachable("Redis is unreachable (connection refused)")


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.delenv(redis_grace.GRACE_ENV, raising=False)
    monkeypatch.setattr("scripts.swarm.controller.connect", refused)
    return tmp_path


def test_grace_defaults_to_two_minutes_and_reads_its_setting():
    assert redis_grace.grace_seconds({}) == 120
    assert redis_grace.grace_seconds({redis_grace.GRACE_ENV: "45"}) == 45


def test_the_marker_lives_under_the_controller_home():
    assert redis_grace.marker({"AGENTIHOOKS_HOME": "/run/x"}) == Path("/run/x/controller/redis-outage")
    assert redis_grace.marker({}) == Path.home() / ".agentihooks" / "controller" / "redis-outage"


def test_the_outage_window_comes_from_the_grace_setting(monkeypatch):
    monkeypatch.setenv(redis_grace.GRACE_ENV, "45")

    assert redis_grace.Outage.from_environ().grace_s == 45


def test_down_for_records_the_first_failure_and_counts_from_it(tmp_path):
    path = tmp_path / "home" / "controller" / "redis-outage"

    assert redis_grace.down_for(path, 100.0) == 0
    assert redis_grace.down_for(path, 130.0) == 30
    redis_grace.cleared(path)
    assert not path.exists()
    redis_grace.cleared(path)


def test_down_for_restarts_the_count_from_an_unreadable_marker(tmp_path):
    path = tmp_path / "redis-outage"
    path.write_text("garbage")

    assert redis_grace.down_for(path, 50.0) == 0
    assert path.read_text() == "50.0"


def test_live_passes_while_redis_refuses_inside_the_grace_window(home, capsys):
    assert controller.main(["live"]) == 0
    assert controller.main(["live"]) == 0
    assert "inside the 120s Redis grace window" in capsys.readouterr().out
    assert (home / "controller" / "redis-outage").exists()


def test_live_fails_once_redis_has_refused_past_the_grace_window(home, capsys):
    marker = home / "controller" / "redis-outage"
    marker.parent.mkdir(parents=True)
    marker.write_text(str(time.time() - 121))

    assert controller.main(["live"]) == 1
    assert capsys.readouterr().out == "controller: Redis is unreachable (connection refused)\n"


def test_live_fails_at_once_with_a_zero_grace_window(home, monkeypatch):
    monkeypatch.setenv(redis_grace.GRACE_ENV, "0")

    assert controller.main(["live"]) == 1


def test_live_rides_out_a_redis_error_raised_by_the_probe_itself(home, monkeypatch):
    from scripts.storage.errors import StoreGone

    def dropped(environ, store):
        raise StoreGone("Connection refused")

    monkeypatch.setattr("scripts.swarm.controller.connect", lambda: "store")
    monkeypatch.setattr(controller_probes, "live", dropped)

    assert controller.main(["live"]) == 0


def test_a_live_probe_that_reaches_redis_clears_the_outage(home, monkeypatch):
    marker = home / "controller" / "redis-outage"
    marker.parent.mkdir(parents=True)
    marker.write_text(str(time.time() - 500))
    monkeypatch.setattr("scripts.swarm.controller.connect", lambda: "store")
    monkeypatch.setattr(controller_probes, "live", lambda environ, store: 0)

    assert controller.main(["live"]) == 0
    assert not marker.exists()


def api_disabled_liveness_command() -> list[str]:
    """Exec command of the chart's controller liveness probe when the control API is disabled."""
    chart = Path(__file__).resolve().parents[1] / "deploy/helm/agentihooks-swarm/templates/controller.yaml"
    probe = chart.read_text().split("- name: controller\n", 1)[1].split("          livenessProbe:\n", 1)[1]
    branch = probe.split("            {{- else }}\n", 1)[1].split("            {{- end }}", 1)[0]
    return yaml.safe_load(textwrap.dedent(branch))["exec"]["command"]


def probe_status(command: list[str], monkeypatch: pytest.MonkeyPatch) -> int:
    """Run a chart probe command in this process and answer the exit status the kubelet exec would read.

    An uncaught exception of a ``python -c`` program exits 1 with its last traceback line on stderr, as the
    interpreter does, so a test can tell a lapsed lease from a crash.
    """
    if command[:2] == ["python", "-c"]:
        try:
            exec(command[2], {})
        except SystemExit as stop:
            return int(stop.code or 0)
        except Exception as error:
            print(f"{type(error).__name__}: {error}", file=sys.stderr)
            return 1
        return 0
    monkeypatch.setattr(sys, "argv", command)
    try:
        install.main()
    except SystemExit as stop:
        return int(stop.code or 0)
    return 0


@pytest.mark.feature("controller-liveness-rides-out-redis-outage")
@pytest.mark.parametrize("replica", [{}, {REPLICA_ENV: "pod-standby"}], ids=["single", "standby"])
def test_api_disabled_liveness_command_stays_live_while_redis_refuses_inside_the_grace_window(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], replica: dict[str, str]
) -> None:
    monkeypatch.setattr("scripts.swarm.store.connect", refused)
    monkeypatch.delenv(controller_probes.PORT_ENV, raising=False)
    monkeypatch.delenv(REPLICA_ENV, raising=False)
    for name, value in replica.items():
        monkeypatch.setenv(name, value)
    command = api_disabled_liveness_command()

    assert [probe_status(command, monkeypatch) for _ in range(2)] == [0, 0]
    assert "live inside the 120s Redis grace window" in capsys.readouterr().out


@pytest.mark.feature("controller-liveness-rides-out-redis-outage")
def test_api_disabled_liveness_command_fails_on_a_lapsed_lease_once_redis_answers(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("fixture", "agentihooks", 2, 0))
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    monkeypatch.setattr("scripts.swarm.controller.connect", lambda: store)
    for name in (controller_probes.PORT_ENV, controller_probes.HOST_SWARMS_ENV, REPLICA_ENV):
        monkeypatch.delenv(name, raising=False)

    assert probe_status(api_disabled_liveness_command(), monkeypatch) == 1
    out, err = capsys.readouterr()
    assert "no live controller lease for ['fixture']" in out + err


def test_ready_still_fails_while_redis_refuses(home, capsys):
    assert controller.main(["ready"]) == 1
    assert capsys.readouterr().out == "controller: Redis is unreachable (connection refused)\n"
    assert not (home / "controller" / "redis-outage").exists()


def test_the_outage_tolerates_errors_inside_the_window_and_resets_on_success():
    clock = Clock()
    outage = redis_grace.Outage(30, clock)

    assert outage.tolerated()
    clock.now = 29
    assert outage.tolerated()
    clock.now = 30
    assert not outage.tolerated()
    outage.ended()
    assert outage.tolerated()


def passes(monkeypatch, errors: list[BaseException]) -> list[int]:
    calls = []

    def run(store, service, proof_swarm):
        calls.append(1)
        raise errors[len(calls) - 1]

    monkeypatch.setattr(controller, "_pass", run)
    monkeypatch.setattr(controller, "scheduled_wait", lambda seconds: None)
    return calls


def test_the_pass_loop_keeps_running_through_redis_errors_inside_the_window(monkeypatch, capsys):
    from scripts.storage.errors import StoreGone

    calls = passes(monkeypatch, [StoreGone("refused"), StoreGone("refused"), StopLoop()])

    with pytest.raises(StopLoop):
        controller._passes(STORE, None, PROOF, False, redis_grace.Outage(30, Clock()))
    assert len(calls) == 3
    assert "inside the Redis grace window" in capsys.readouterr().err


def test_the_pass_loop_ends_once_redis_errors_outlast_the_window(monkeypatch):
    from scripts.storage.errors import StoreGone

    clock = Clock()
    calls = passes(monkeypatch, [StoreGone("refused"), StoreGone("refused")])
    monkeypatch.setattr(controller, "scheduled_wait", lambda seconds: setattr(clock, "now", clock.now + 31))

    with pytest.raises(Unreachable, match="past the 30s grace window"):
        controller._passes(STORE, None, PROOF, False, redis_grace.Outage(30, clock))
    assert len(calls) == 2


def test_a_single_pass_reports_a_tolerated_redis_error_as_failed(monkeypatch):
    from scripts.storage.errors import StoreGone

    passes(monkeypatch, [StoreGone("refused")])

    assert controller._passes(STORE, None, PROOF, True, redis_grace.Outage(30, Clock())) == 1


def test_a_pass_that_reaches_redis_clears_a_probe_outage(home, monkeypatch):
    marker = home / "controller" / "redis-outage"
    marker.parent.mkdir(parents=True)
    marker.write_text(str(time.time() - 500))
    monkeypatch.setattr(controller, "_pass", lambda store, service, proof_swarm: None)

    assert controller._passes(STORE, None, PROOF, True, redis_grace.Outage(30, Clock())) == 0
    assert not marker.exists()


def test_live_fails_at_once_on_a_swarm_error_other_than_redis(home, monkeypatch, capsys):
    def misconfigured():
        raise SwarmError("swarm fixture is not configured")

    monkeypatch.setattr("scripts.swarm.controller.connect", misconfigured)

    assert controller.main(["live"]) == 1
    assert capsys.readouterr().out == "controller: swarm fixture is not configured\n"
    assert not (home / "controller" / "redis-outage").exists()


def unreachable() -> Unreachable:
    """What connect raises while the store does not answer."""
    from scripts.storage.errors import StoreGone

    refused = Unreachable("Redis is unreachable (connection refused)")
    refused.__cause__ = StoreGone("connection refused")
    return refused


def test_startup_retries_a_refused_connect_inside_the_window(monkeypatch, capsys):
    attempts = []

    def connect():
        attempts.append(1)
        if len(attempts) < 3:
            raise unreachable()
        return "store"

    monkeypatch.setattr(controller, "connect", connect)
    monkeypatch.setattr(controller, "scheduled_wait", lambda seconds: None)

    assert controller._reached({}) == "store"
    assert len(attempts) == 3
    said = capsys.readouterr().err.splitlines()
    assert [line.startswith("controller: ") and "connection refused" in line for line in said[:2]] == [True, True]


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_startup_waits_for_as_long_as_the_store_stays_away(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import gate_wait

    attempts: list[int] = []
    waited: list[float] = []

    def connect() -> str:
        attempts.append(1)
        if len(attempts) <= 200:
            raise unreachable()
        return "store"

    monkeypatch.setattr(controller, "connect", connect)
    monkeypatch.setattr(controller, "scheduled_wait", waited.append)

    assert controller._reached({}) == "store"
    assert max(waited) == gate_wait.PAUSE_CAP_S
    assert sum(waited) > 5 * redis_grace.DEFAULT_GRACE_S


def test_startup_answers_the_live_probe_for_as_long_as_it_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager

    from scripts.swarm_v2 import control_service

    seen: list[str] = []

    @contextmanager
    def starting(environ: dict[str, str]):
        seen.append(f"answering {environ}")
        try:
            yield []
        finally:
            seen.append("closed")

    def connect() -> str:
        seen.append("asked")
        if seen.count("asked") < 3:
            raise unreachable()
        return "store"

    monkeypatch.setattr(control_service, "starting", starting)
    monkeypatch.setattr(controller, "connect", connect)
    monkeypatch.setattr(controller, "scheduled_wait", lambda seconds: None)

    assert controller._reached({"PORT": "8"}) == "store"
    assert seen == ["answering {'PORT': '8'}", "asked", "asked", "asked", "closed"]


def test_startup_ends_at_once_on_a_swarm_error_other_than_a_store_that_is_away(monkeypatch: pytest.MonkeyPatch) -> None:
    def connect() -> str:
        raise Unreachable("swarm fixture is not configured")

    monkeypatch.setattr(controller, "connect", connect)
    monkeypatch.setattr(controller, "scheduled_wait", lambda seconds: pytest.fail("waited on what cannot change"))

    with pytest.raises(Unreachable, match="not configured"):
        controller._reached({})


def refusing_wait(seconds: float) -> None:
    """Stand in for the scheduler timer while Redis refuses its state reads."""
    from scripts.storage.errors import StoreGone

    raise StoreGone("Error 111 connecting to agentihooks-swarm-redis:6379. Connection refused.")


@pytest.mark.feature("controller-waits-ride-out-redis-outage")
def test_the_pass_loop_rides_out_redis_refusing_its_waits_between_passes(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.storage.errors import StoreGone

    outcomes: list[BaseException | None] = [None, StoreGone("refused"), StopLoop()]
    calls: list[int] = []
    slept: list[float] = []

    def run(store: RedisStore, service: object, proof_swarm: ModuleType) -> None:
        calls.append(1)
        if (outcome := outcomes[len(calls) - 1]) is not None:
            raise outcome

    monkeypatch.setattr(controller, "_pass", run)
    monkeypatch.setattr(controller, "scheduled_wait", refusing_wait)
    monkeypatch.setattr(controller, "sleep", slept.append)

    with pytest.raises(StopLoop):
        controller._passes(STORE, None, PROOF, False, redis_grace.Outage(30, Clock()))
    assert len(calls) == 3
    assert len(slept) == 2
    assert 0 < slept[0] <= lease.tick_ms() / 1000
    assert slept[1] == lease.tick_ms() / 1000
    assert capsys.readouterr().err.count("waiting on the local clock") == 2


@pytest.mark.feature("controller-waits-ride-out-redis-outage")
def test_startup_rides_out_redis_refusing_its_retry_wait(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import gate_wait

    attempts: list[int] = []
    slept: list[float] = []

    def connect() -> str:
        attempts.append(1)
        if len(attempts) < 2:
            raise unreachable()
        return "store"

    monkeypatch.setattr(controller, "connect", connect)
    monkeypatch.setattr(controller, "scheduled_wait", refusing_wait)
    monkeypatch.setattr(controller, "sleep", slept.append)

    assert controller._reached({}) == "store"
    assert len(attempts) == 2
    assert slept == [gate_wait.PAUSE_S]
    assert "waiting on the local clock" in capsys.readouterr().err
