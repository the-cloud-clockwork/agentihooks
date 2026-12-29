import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import daemon, registry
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
@pytest.mark.parametrize("error", ["NotPermitted", "StoreRefused"])
def test_a_refused_step_write_keeps_the_timer_running(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    capsys: pytest.CaptureFixture[str],
    error: str,
    tmp_path: Path,
) -> None:
    from scripts.storage import errors
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    stop, _ = member_loop
    marker = tmp_path / "ready"
    monkeypatch.setenv("HIVE_READY_FILE", str(marker))
    monkeypatch.setattr(daemon, "beat", Mock(side_effect=getattr(errors, error)("write refused for member:quota")))

    def wait(delay: float, timeout: float) -> None:
        assert not stop.is_set()
        assert not marker.exists()
        raise KeyboardInterrupt

    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    assert "member:quota" in capsys.readouterr().err


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("error", ["StoreGone", "StoreSilent", "ValueError", "BadValue", "Changed"])
def test_transport_reconnect_and_programming_errors_keep_their_existing_boundary(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    error: str,
) -> None:
    from scripts.storage import errors

    failure = ValueError if error == "ValueError" else getattr(errors, error)
    stop, _ = member_loop
    first, second = object(), object()
    connect = Mock(side_effect=[(first, first), (second, second)])
    monkeypatch.setattr(daemon, "beat", Mock(side_effect=failure("failed")))
    monkeypatch.setattr(daemon, "_back_off", Mock(side_effect=KeyboardInterrupt))
    expected = failure if error in {"ValueError", "BadValue", "Changed"} else KeyboardInterrupt
    with pytest.raises(expected):
        daemon.run(connect)
    assert connect.call_count == 1
    assert stop.is_set()


@pytest.mark.feature("hive-daemon-survives-contention")
def test_a_beat_that_meets_inbox_contention_is_skipped_and_the_next_one_writes(
    monkeypatch: pytest.MonkeyPatch,
    member_loop: tuple[threading.Event, list[float]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.inbox.receipts import InboxContention
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    registry.register(redis, "member", "worker", [])
    beats = 0

    def record() -> dict[str, Any]:
        stored = registry.show(redis, "member")
        assert stored is not None
        return stored

    def beat(client: object, hive: str) -> None:
        nonlocal beats
        beats += 1
        if beats == 1:
            raise InboxContention("the inbox changed meanwhile; run it again")
        if beats == 2:
            assert record()["daemon_write_failures"] == [
                {"step": "beat", "error": "InboxContention: the inbox changed meanwhile; run it again", "count": 1}
            ]
            registry.beat(redis, hive, {"heartbeat_at": 2000})
            return
        assert record()["heartbeat_at"] == 2000
        assert record()["daemon_write_failures"] == []
        raise KeyboardInterrupt

    monkeypatch.setattr(daemon, "beat", beat)
    monkeypatch.setattr(daemon, "scheduled_wait", lambda delay, timeout: None)
    connect = Mock(return_value=(redis, redis))
    with pytest.raises(KeyboardInterrupt):
        daemon.run(connect)
    connect.assert_called_once_with()
    assert (
        "hive beat failed (InboxContention: the inbox changed meanwhile; run it again); skipping this step"
        in capsys.readouterr().err
    )


@pytest.mark.feature("hive-daemon-survives-contention")
def test_another_delivery_error_still_leaves_the_loop(
    monkeypatch: pytest.MonkeyPatch, member_loop: tuple[threading.Event, list[float]]
) -> None:
    from scripts.inbox.receipts import DispatchError

    monkeypatch.setattr(daemon, "beat", Mock(side_effect=DispatchError("wrong payload")))
    with pytest.raises(DispatchError, match="wrong payload"):
        daemon.run(Mock(return_value=(object(), object())))


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("step", ["timer", "beat", "typed time"])
def test_repeated_refused_writes_raise_one_health_finding_until_recovery(
    monkeypatch: pytest.MonkeyPatch, member_loop: tuple[threading.Event, list[float]], step: str
) -> None:
    from scripts.storage.errors import NotPermitted
    from tests.store_double import StoreDouble

    redis = StoreDouble()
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
            assert record == [{"step": step, "error": "NotPermitted: write refused for refused-key", "count": 3}]
            assert current[0].subject == f"member/{step}"
            assert current[0].summary == f"Hive worker keeps failing its {step} step"
            assert current[0].threshold == "three consecutive failed writes"
        if beats == 5:
            stored = registry.show(redis, hive)
            assert stored is not None and stored["daemon_write_failures"] == []
            raise KeyboardInterrupt
        if step == "beat" and beats <= 3:
            raise NotPermitted("write refused for refused-key")

    calls = 0

    def wait(delay: float, timeout: float) -> None:
        nonlocal calls
        calls += 1
        if step == "timer" and calls <= 3:
            raise NotPermitted("write refused for refused-key")

    sent = 0

    def resend(client: object) -> None:
        nonlocal sent
        sent += 1
        if step == "typed time" and sent <= 3:
            raise NotPermitted("write refused for refused-key")

    monkeypatch.setattr("scripts.swarm.typed_time.resend", resend)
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
    from scripts.storage.errors import NotPermitted
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    registry.register(redis, "member", "worker", [])
    registry.beat(redis, "member", {"heartbeat_at": 1000})
    write = registry.beat
    reports: list[dict[str, Any]] = []
    beats = 0
    stop, _ = member_loop

    def publish(client: Any, hive: str, fields: dict[str, Any]) -> None:
        reports.append(fields)
        if len(reports) == 1:
            raise NotPermitted(f"write refused for {registry.key(hive)}")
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
    monkeypatch.setattr(daemon, "scheduled_wait", Mock(side_effect=NotPermitted("scheduler:revision refused")))
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    assert len(reports) == 2
    error = capsys.readouterr().err
    assert "failure report failed" in error and registry.key("member") in error


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("error", ["StoreGone", "StoreSilent"])
def test_transport_loss_while_reporting_keeps_the_reconnect_boundary(
    monkeypatch: pytest.MonkeyPatch, member_loop: tuple[threading.Event, list[float]], error: str
) -> None:
    from scripts.storage import errors
    from tests.store_double import StoreDouble

    failure = getattr(errors, error)
    redis = StoreDouble()
    stop, _ = member_loop
    monkeypatch.setattr(daemon, "beat", lambda client, hive: None)
    monkeypatch.setattr(daemon, "scheduled_wait", Mock(side_effect=errors.NotPermitted("scheduler:revision refused")))
    monkeypatch.setattr(registry, "beat", Mock(side_effect=failure("connection lost")))
    backoff = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(daemon, "_back_off", backoff)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    assert isinstance(backoff.call_args.args[0], failure)
    assert stop.is_set()


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_a_fresh_daemon_heartbeat_clears_the_previous_daemons_failure(
    monkeypatch: pytest.MonkeyPatch, member_loop: tuple[threading.Event, list[float]]
) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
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
    from scripts.hive import daemon_failures
    from scripts.storage.errors import NotPermitted
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    registry.register(redis, "member", "worker", [])
    publish = Mock(wraps=registry.beat)
    monkeypatch.setattr(daemon_failures.registry, "beat", publish)
    failures = daemon_failures.WriteFailures()
    assert failures.step("timer", lambda: None)
    failures.publish(redis, "member")
    publish.assert_not_called()
    denied = NotPermitted("write refused")
    denied.add_note("store incr keys: scheduler:revision")
    action = Mock(side_effect=denied)
    for count in range(1, 4):
        assert not failures.step("timer", action)
        failures.publish(redis, "member")
        stored = registry.show(redis, "member")
        assert stored is not None
        assert stored["daemon_write_failures"] == [
            {
                "step": "timer",
                "error": "NotPermitted: write refused; store incr keys: scheduler:revision",
                "count": count,
            }
        ]
        publish.reset_mock()
        failures.publish(redis, "member")
        publish.assert_not_called()

    assert not failures.step("beat", Mock(side_effect=NotPermitted("member:quota")))
    failures.publish(redis, "member")
    stored = registry.show(redis, "member")
    assert stored is not None and len(stored["daemon_write_failures"]) == 2
    assert failures.step("timer", lambda: None)
    failures.publish(redis, "member")
    stored = registry.show(redis, "member")
    assert stored is not None
    assert stored["daemon_write_failures"] == [{"step": "beat", "error": "NotPermitted: member:quota", "count": 1}]
    assert failures.step("beat", lambda: None)
    failures.publish(redis, "member")
    stored = registry.show(redis, "member")
    assert stored is not None and stored["daemon_write_failures"] == []
    assert (
        "hive timer failed (NotPermitted: write refused; store incr keys: scheduler:revision); skipping this step"
        in capsys.readouterr().err
    )


@pytest.mark.feature("hive-daemon-survives-refused-write")
@pytest.mark.parametrize("failure", ["NotPermitted", "StateConflict"])
def test_refused_failure_publication_retries_the_same_fields_then_stops(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    from scripts.events.bus import StateConflict
    from scripts.hive import daemon_failures
    from scripts.storage.errors import NotPermitted

    redis = object()
    failures = daemon_failures.WriteFailures()
    assert not failures.step("beat", Mock(side_effect=NotPermitted("member:quota")))
    capsys.readouterr()
    error = StateConflict if failure == "StateConflict" else NotPermitted
    publish = Mock(side_effect=[error("refused member:record"), None])
    monkeypatch.setattr(daemon_failures.registry, "beat", publish)
    expected = (
        redis,
        "member",
        {"daemon_write_failures": [{"step": "beat", "error": "NotPermitted: member:quota", "count": 1}]},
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
    from scripts.hive import daemon_failures
    from scripts.storage.errors import NotPermitted

    stop = Mock(spec=threading.Event)
    monkeypatch.setattr(daemon_failures.time, "monotonic", lambda: now)
    recovery = daemon_failures.RecoveryWait(stop, deadline)
    failures = daemon_failures.WriteFailures()
    assert not failures.step("timer", Mock(side_effect=NotPermitted("scheduler:revision")), recovery)
    stop.wait.assert_called_once_with(remaining)
    stop.reset_mock()
    assert failures.step("timer", lambda: None, recovery)
    stop.wait.assert_not_called()
