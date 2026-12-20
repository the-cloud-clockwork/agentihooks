import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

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
    iterations = iter(range(8))

    def bounded_start(environ: Any, worker: Any, attempted: float) -> tuple[None, float]:
        next(iterations)
        return None, attempted

    def event() -> threading.Event:
        return stop if sys._getframe(1).f_globals.get("__name__") == daemon.__name__ else new_event()

    monkeypatch.setattr(daemon.threading, "Event", event)
    monkeypatch.setattr(daemon, "_keep_helpers", lambda helpers, args: None)
    monkeypatch.setattr(daemon, "fill_operator_env", lambda: None)
    monkeypatch.setattr(daemon, "carry_lab", lambda environ: None)
    monkeypatch.setattr(daemon, "hive_id", lambda: "member")
    monkeypatch.setattr(daemon, "_moved", lambda loaded: False)
    monkeypatch.setattr(daemon.quota_refresh, "refresh", lambda environ: None)
    monkeypatch.setattr(daemon.quota_refresh, "start", bounded_start)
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
    import fakeredis
    from redis.exceptions import NoPermissionError

    from scripts.scheduler import process_timer

    monkeypatch.setattr(process_timer, "_retry_at", 0.0)
    server = fakeredis.FakeServer()
    redis = fakeredis.FakeRedis(server=server, decode_responses=True)
    waiter = fakeredis.FakeRedis(server=server, decode_responses=True)
    revision = RedisStateStore(waiter, bucket())._revision

    def refuse_revision(script: str, count: int, *args: object) -> None:
        assert count == 5 and args[1] == revision
        raise NoPermissionError(f"write refused for {revision}")

    evaluate = Mock(side_effect=refuse_revision)
    monkeypatch.setattr(waiter, "eval", evaluate)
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
        evaluate.assert_called_once()
        assert len(waits) == 1 and 0 < waits[0] <= daemon.BEAT_SECONDS
        assert agent.poll() is None
        error = capsys.readouterr().err
        assert "NoPermissionError" in error and revision in error
    finally:
        agent.terminate()
        agent.communicate(timeout=10)


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("error", ["NoPermissionError", "ResponseError"])
def test_a_refused_step_write_keeps_the_timer_running(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    capsys: pytest.CaptureFixture[str],
    error: str,
    tmp_path: Path,
) -> None:
    import fakeredis
    from redis import exceptions

    redis = fakeredis.FakeRedis(decode_responses=True)
    stop, _ = member_loop
    marker = tmp_path / "ready"
    monkeypatch.setenv("HIVE_READY_FILE", str(marker))
    monkeypatch.setattr(daemon, "beat", Mock(side_effect=getattr(exceptions, error)("write refused for member:quota")))

    def wait(delay: float, state: object, timeout: float) -> None:
        assert not stop.is_set()
        assert not marker.exists()
        raise KeyboardInterrupt

    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    assert "member:quota" in capsys.readouterr().err


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("error", ["ConnectionError", "TimeoutError", "ValueError", "DataError", "WatchError"])
def test_transport_reconnect_and_programming_errors_keep_their_existing_boundary(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    error: str,
) -> None:
    from redis import exceptions

    failure = ValueError if error == "ValueError" else getattr(exceptions, error)
    stop, _ = member_loop
    first, second = object(), object()
    connect = Mock(side_effect=[(first, first), (second, second)])
    monkeypatch.setattr(daemon, "beat", Mock(side_effect=failure("failed")))
    monkeypatch.setattr(daemon, "_back_off", Mock(side_effect=KeyboardInterrupt))
    expected = failure if error in {"ValueError", "DataError", "WatchError"} else KeyboardInterrupt
    with pytest.raises(expected):
        daemon.run(connect)
    assert connect.call_count == 1
    assert stop.is_set()


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("step", ["timer", "beat"])
def test_repeated_refused_writes_raise_one_health_finding_until_recovery(
    monkeypatch: pytest.MonkeyPatch, member_loop: tuple[threading.Event, list[float]], step: str
) -> None:
    import fakeredis
    from redis.exceptions import NoPermissionError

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
            assert record == [{"step": step, "error": "NoPermissionError: write refused for refused-key", "count": 3}]
            assert current[0].subject == f"member/{step}"
            assert current[0].summary == f"Hive worker keeps failing its {step} step"
            assert current[0].threshold == "three consecutive failed writes"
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
    import fakeredis
    from redis.exceptions import NoPermissionError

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
@pytest.mark.parametrize("error", ["ConnectionError", "TimeoutError"])
def test_transport_loss_while_reporting_keeps_the_reconnect_boundary(
    monkeypatch: pytest.MonkeyPatch, member_loop: tuple[threading.Event, list[float]], error: str
) -> None:
    import fakeredis
    from redis import exceptions

    failure = getattr(exceptions, error)
    redis = fakeredis.FakeRedis(decode_responses=True)
    stop, _ = member_loop
    monkeypatch.setattr(daemon, "beat", lambda client, hive: None)
    monkeypatch.setattr(
        daemon, "scheduled_wait", Mock(side_effect=exceptions.NoPermissionError("scheduler:revision refused"))
    )
    monkeypatch.setattr(registry, "beat", Mock(side_effect=failure("connection lost")))
    backoff = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(daemon, "_back_off", backoff)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    assert isinstance(backoff.call_args.args[0], failure)
    assert stop.is_set()


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_a_keyless_direct_write_refusal_reports_its_real_key(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    import fakeredis
    from redis import Redis
    from redis.exceptions import NoPermissionError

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
    import fakeredis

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


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_failure_reports_keep_exact_counts_and_clear_only_the_recovered_step(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import fakeredis
    from redis.exceptions import NoPermissionError

    from scripts.hive import daemon_failures

    redis = fakeredis.FakeRedis(decode_responses=True)
    registry.register(redis, "member", "worker", [])
    publish = Mock(wraps=registry.beat)
    monkeypatch.setattr(daemon_failures.registry, "beat", publish)
    failures = daemon_failures.WriteFailures()
    assert failures.step("timer", lambda: None)
    failures.publish(redis, "member")
    publish.assert_not_called()
    denied = NoPermissionError("write refused")
    denied.add_note("Redis INCR keys: scheduler:revision")
    action = Mock(side_effect=denied)
    for count in range(1, 4):
        assert not failures.step("timer", action)
        failures.publish(redis, "member")
        stored = registry.show(redis, "member")
        assert stored is not None
        assert stored["daemon_write_failures"] == [
            {
                "step": "timer",
                "error": "NoPermissionError: write refused; Redis INCR keys: scheduler:revision",
                "count": count,
            }
        ]
        publish.reset_mock()
        failures.publish(redis, "member")
        publish.assert_not_called()

    assert not failures.step("beat", Mock(side_effect=NoPermissionError("member:quota")))
    failures.publish(redis, "member")
    stored = registry.show(redis, "member")
    assert stored is not None and len(stored["daemon_write_failures"]) == 2
    assert failures.step("timer", lambda: None)
    failures.publish(redis, "member")
    stored = registry.show(redis, "member")
    assert stored is not None
    assert stored["daemon_write_failures"] == [{"step": "beat", "error": "NoPermissionError: member:quota", "count": 1}]
    assert failures.step("beat", lambda: None)
    failures.publish(redis, "member")
    stored = registry.show(redis, "member")
    assert stored is not None and stored["daemon_write_failures"] == []
    assert (
        "hive timer failed (NoPermissionError: write refused; Redis INCR keys: scheduler:revision); skipping this step"
        in capsys.readouterr().err
    )


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("failure", ["NoPermissionError", "StateConflict"])
def test_refused_failure_publication_retries_the_same_fields_then_stops(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    from redis.exceptions import NoPermissionError

    from scripts.events.bus import StateConflict
    from scripts.hive import daemon_failures

    redis = object()
    failures = daemon_failures.WriteFailures()
    assert not failures.step("beat", Mock(side_effect=NoPermissionError("member:quota")))
    capsys.readouterr()
    error = StateConflict if failure == "StateConflict" else NoPermissionError
    publish = Mock(side_effect=[error("refused member:record"), None])
    monkeypatch.setattr(daemon_failures.registry, "beat", publish)
    expected = (
        redis,
        "member",
        {"daemon_write_failures": [{"step": "beat", "error": "NoPermissionError: member:quota", "count": 1}]},
    )
    failures.publish(redis, "member")
    publish.assert_called_once_with(*expected)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"hive failure report failed ({failure}: refused member:record); retrying next beat\n"
    failures.publish(redis, "member")
    assert [call.args for call in publish.call_args_list] == [expected, expected]
    failures.publish(redis, "member")
    assert publish.call_count == 2


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize(("now", "deadline", "remaining"), [(10.0, 10.5, 0.5), (11.0, 10.5, 0.0)])
def test_timer_recovery_wait_uses_only_the_remaining_deadline(
    monkeypatch: pytest.MonkeyPatch, now: float, deadline: float, remaining: float
) -> None:
    from redis.exceptions import NoPermissionError

    from scripts.hive import daemon_failures

    stop = Mock(spec=threading.Event)
    monkeypatch.setattr(daemon_failures.time, "monotonic", lambda: now)
    recovery = daemon_failures.RecoveryWait(stop, deadline)
    failures = daemon_failures.WriteFailures()
    assert not failures.step("timer", Mock(side_effect=NoPermissionError("scheduler:revision")), recovery)
    stop.wait.assert_called_once_with(remaining)
    stop.reset_mock()
    assert failures.step("timer", lambda: None, recovery)
    stop.wait.assert_not_called()
