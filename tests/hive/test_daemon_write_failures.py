import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import fakeredis
import pytest
from redis.exceptions import ConnectionError, DataError, NoPermissionError, ResponseError, TimeoutError, WatchError

from scripts.events.redis_state import RedisStateStore
from scripts.hive import daemon, registry
from scripts.scheduler.core import bucket
from scripts.swarm.health import hive_writes


@pytest.fixture
def member_loop(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, list[float]]:
    stop = threading.Event()
    waits: list[float] = []
    monkeypatch.setattr(stop, "wait", lambda delay: waits.append(delay))
    new_event = threading.Event

    def event() -> threading.Event:
        return stop if sys._getframe(1).f_globals.get("__name__") == daemon.__name__ else new_event()

    monkeypatch.setattr(daemon.threading, "Event", event)
    monkeypatch.setattr(daemon, "_keep_helpers", lambda helpers, args: None)
    monkeypatch.setattr(daemon, "fill_operator_env", lambda: None)
    monkeypatch.setattr(daemon, "carry_lab", lambda environ: None)
    monkeypatch.setattr(daemon, "hive_id", lambda: "member")
    monkeypatch.setattr(daemon, "_moved", lambda loaded: False)
    monkeypatch.setattr(daemon.quota_refresh, "refresh", lambda environ: None)
    monkeypatch.setattr(daemon.quota_refresh, "start", lambda environ, worker, attempted: (None, attempted))
    monkeypatch.setattr(daemon.github_app_cli, "renew", lambda renewed, now: renewed)
    monkeypatch.setattr(daemon.bundle_refresh, "refresh", lambda bundled, now, environ: bundled)
    monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_STATE_BACKEND", "redis")
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.delenv("HIVE_READY_FILE", raising=False)
    return stop, waits


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_a_refused_timer_revision_write_keeps_the_member_and_its_live_agent_running(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = fakeredis.FakeServer()
    redis = fakeredis.FakeRedis(server=server, decode_responses=True)
    waiter = fakeredis.FakeRedis(server=server, decode_responses=True)
    open_pipeline = waiter.pipeline

    def refuse_revision(key: str) -> None:
        raise NoPermissionError(f"write refused for {key}")

    def pipeline() -> Any:
        pipe = open_pipeline()
        monkeypatch.setattr(pipe, "incr", refuse_revision)
        return pipe

    monkeypatch.setattr(waiter, "pipeline", pipeline)
    revision = RedisStateStore(waiter, bucket())._revision
    stop, waits = member_loop
    beats: list[str] = []
    helpers: list[threading.Event] = []
    monkeypatch.setattr(daemon, "_keep_helpers", lambda current, args: helpers.append(args[-1]))
    connect = Mock(return_value=(redis, waiter))
    agent = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)

    def beat(client: object, hive: str) -> None:
        assert client is redis
        assert agent.poll() is None
        assert not stop.is_set()
        beats.append(hive)
        if len(beats) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(daemon, "beat", beat)
    try:
        with pytest.raises(KeyboardInterrupt):
            daemon.run(connect)
        assert beats == ["member", "member"]
        assert helpers == [stop, stop]
        assert connect.call_count == 1
        assert len(waits) == 1 and 0 < waits[0] <= daemon.BEAT_SECONDS
        assert agent.poll() is None
        error = capsys.readouterr().err
        assert "NoPermissionError" in error and revision in error
    finally:
        agent.terminate()
        agent.communicate(timeout=10)


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("error", [NoPermissionError, ResponseError])
def test_a_refused_step_write_keeps_the_timer_running(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    capsys: pytest.CaptureFixture[str],
    error: type[ResponseError],
    tmp_path: Path,
) -> None:
    redis = fakeredis.FakeRedis(decode_responses=True)
    stop, _ = member_loop
    marker = tmp_path / "ready"
    monkeypatch.setenv("HIVE_READY_FILE", str(marker))
    monkeypatch.setattr(daemon, "beat", Mock(side_effect=error("write refused for member:quota")))

    def wait(delay: float, state: object, timeout: float) -> None:
        assert not stop.is_set()
        assert not marker.exists()
        raise KeyboardInterrupt

    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    assert "member:quota" in capsys.readouterr().err


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("error", [ConnectionError, TimeoutError, ValueError, DataError, WatchError])
def test_transport_reconnect_and_programming_errors_keep_their_existing_boundary(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    error: type[Exception],
) -> None:
    stop, _ = member_loop
    first, second = object(), object()
    connect = Mock(side_effect=[(first, first), (second, second)])
    monkeypatch.setattr(daemon, "beat", Mock(side_effect=error("failed")))
    monkeypatch.setattr(daemon, "_back_off", Mock(side_effect=KeyboardInterrupt))
    expected = error if issubclass(error, (ValueError, DataError, WatchError)) else KeyboardInterrupt
    with pytest.raises(expected):
        daemon.run(connect)
    assert connect.call_count == 1
    assert stop.is_set()


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("step", ["timer", "beat"])
def test_repeated_refused_writes_raise_one_health_finding_until_recovery(
    monkeypatch: pytest.MonkeyPatch, member_loop: tuple[threading.Event, list[float]], step: str
) -> None:
    redis = fakeredis.FakeRedis(decode_responses=True)
    stop, _ = member_loop
    registry.register(redis, "member", "worker", [])
    registry.beat(redis, "member", {"heartbeat_at": 1000})
    beats = 0
    outcomes: list[list[str]] = []

    def beat(client: object, hive: str) -> None:
        nonlocal beats
        beats += 1
        assert not stop.is_set()
        current = hive_writes.findings(redis)
        outcomes.append([found.kind for found in current])
        if beats == 4:
            assert current[0].measure == 3
            assert "refused-key" in " ".join(current[0].evidence)
            stored = registry.show(redis, hive)
            assert stored is not None
            record = stored["daemon_write_failures"]
            assert len(record) == 1 and record[0]["count"] == 3
        if beats == 5:
            stored = registry.show(redis, hive)
            assert stored is not None and stored["daemon_write_failures"] == []
            raise KeyboardInterrupt
        if step == "beat" and beats <= 3:
            raise NoPermissionError("write refused for refused-key")

    calls = 0

    def wait(delay: float, state: object, timeout: float) -> None:
        nonlocal calls
        calls += 1
        if step == "timer" and calls <= 3:
            raise NoPermissionError("write refused for refused-key")

    monkeypatch.setattr(daemon, "beat", beat)
    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    assert outcomes == [[], [], [], ["daemon write failure"], []]


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_a_refused_failure_report_is_retried_without_stopping_the_member(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    redis = fakeredis.FakeRedis(decode_responses=True)
    registry.register(redis, "member", "worker", [])
    registry.beat(redis, "member", {"heartbeat_at": 1000})
    write = registry.beat
    reports: list[dict[str, Any]] = []
    beats = 0
    stop, _ = member_loop

    def publish(client: Any, hive: str, fields: dict[str, Any]) -> None:
        reports.append(fields)
        if len(reports) == 1:
            raise NoPermissionError(f"write refused for {registry.key(hive)}")
        write(client, hive, fields)

    def beat(client: object, hive: str) -> None:
        nonlocal beats
        beats += 1
        assert not stop.is_set()
        if beats == 3:
            stored = registry.show(redis, hive)
            assert stored is not None
            assert stored["daemon_write_failures"][0]["count"] == 2
            raise KeyboardInterrupt

    monkeypatch.setattr(registry, "beat", publish)
    monkeypatch.setattr(daemon, "beat", beat)
    monkeypatch.setattr(daemon, "scheduled_wait", Mock(side_effect=NoPermissionError("scheduler:revision refused")))
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    assert len(reports) == 2
    error = capsys.readouterr().err
    assert "failure report failed" in error and registry.key("member") in error


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("error", [ConnectionError, TimeoutError])
def test_transport_loss_while_reporting_keeps_the_reconnect_boundary(
    monkeypatch: pytest.MonkeyPatch, member_loop: tuple[threading.Event, list[float]], error: type[Exception]
) -> None:
    redis = fakeredis.FakeRedis(decode_responses=True)
    stop, _ = member_loop
    monkeypatch.setattr(daemon, "beat", lambda client, hive: None)
    monkeypatch.setattr(daemon, "scheduled_wait", Mock(side_effect=NoPermissionError("scheduler:revision refused")))
    monkeypatch.setattr(registry, "beat", Mock(side_effect=error("connection lost")))
    backoff = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(daemon, "_back_off", backoff)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    assert isinstance(backoff.call_args.args[0], error)
    assert stop.is_set()


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_a_keyless_direct_write_refusal_reports_its_real_key(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from redis import Redis

    from scripts.hive import orders

    server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=server, decode_responses=True)
    registry.register(admin, "member", "worker", [])
    registry.beat(admin, "member", {"heartbeat_at": 1000})
    source = fakeredis.FakeRedis(server=server, decode_responses=True)
    denied_key = orders.Orders(source).pod("member", orders.POD)
    original = Redis.execute_command

    def execute(client: Redis, *args: Any, **kwargs: Any) -> Any:
        if args[:2] == ("SET", denied_key):
            raise NoPermissionError("No permissions to access a key")
        return original(client, *args, **kwargs)

    monkeypatch.setattr(Redis, "execute_command", execute)
    redis, waiter = daemon.clients(source)
    with pytest.raises(NoPermissionError) as denied:
        orders.alive(redis, "member")
    assert denied_key not in str(denied.value)
    stop, _ = member_loop
    waits = 0

    def wait(delay: float, state: object, timeout: float) -> None:
        nonlocal waits
        waits += 1
        assert not stop.is_set()
        if waits == 4:
            found = hive_writes.findings(admin)
            assert len(found) == 1 and found[0].measure == 3
            assert denied_key in " ".join(found[0].evidence)
            raise KeyboardInterrupt

    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, waiter))
    assert denied_key in capsys.readouterr().err


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_a_fresh_daemon_heartbeat_clears_the_previous_daemons_failure(
    monkeypatch: pytest.MonkeyPatch, member_loop: tuple[threading.Event, list[float]]
) -> None:
    redis = fakeredis.FakeRedis(decode_responses=True)
    registry.register(redis, "member", "worker", [])
    registry.beat(
        redis,
        "member",
        {"daemon_write_failures": [{"step": "timer", "error": "previous scheduler refusal", "count": 3}]},
    )
    monkeypatch.setattr(
        daemon, "observe", lambda **kwargs: {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    )
    daemon.JOINED.discard("member")
    daemon.beat(redis, "member")
    stored = registry.show(redis, "member")
    assert stored is not None and stored["daemon_write_failures"] == []
