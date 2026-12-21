import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from redis import exceptions

from scripts.events.bus import StateConflict
from scripts.hive import daemon, daemon_failures

pytestmark = pytest.mark.unit


@pytest.mark.feature("hive-recoverable-writes")
@pytest.mark.parametrize("error", [StateConflict, exceptions.ConnectionError, exceptions.TimeoutError])
def test_failed_step_publishes_and_waits_until_its_deadline(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    stop = Mock()
    report = Mock()
    monkeypatch.setattr(daemon_failures.registry, "beat", report)
    monkeypatch.setattr(daemon_failures, "time", SimpleNamespace(monotonic=lambda: 10.0))
    writes = daemon_failures.WriteFailures()
    recovery = daemon_failures.RecoveryWait(stop, 13)
    assert not writes.step("timer", Mock(side_effect=error("lost")), recovery)
    assert writes.active["timer"]["count"] == 1
    stop.wait.assert_called_once_with(3)
    writes.publish("store", "hive")
    report.assert_called_once_with("store", "hive", {"daemon_write_failures": [writes.active["timer"]]})
    assert writes.step("timer", lambda: None)
    assert not writes.active


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon, "fill_operator_env", Mock())
    monkeypatch.setattr(daemon, "carry_lab", Mock())
    monkeypatch.setattr(daemon, "hive_id", lambda: "local")
    monkeypatch.setattr(daemon, "_moved", lambda loaded: False)
    monkeypatch.setattr(daemon, "revision", Mock())
    monkeypatch.setattr(daemon, "timer_state", lambda client: client)
    monkeypatch.setattr(daemon.dispatch, "busy", lambda: False)
    monkeypatch.setattr(daemon.quota_refresh, "refresh", Mock())
    monkeypatch.setattr(daemon.quota_refresh, "start", Mock(return_value=(None, 0)))
    monkeypatch.setattr(daemon.master_login_recovery, "start", Mock(return_value=(None, 0)))
    monkeypatch.setattr(daemon.github_app_cli, "renew", Mock())
    monkeypatch.setattr(daemon.bundle_refresh, "refresh", Mock())
    monkeypatch.setattr(daemon.registry, "beat", Mock(return_value={}))
    monkeypatch.delenv("HIVE_READY_FILE", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_HIVE_RECONNECT_SECONDS", raising=False)


@pytest.mark.feature("hive-beat-reconnect")
@pytest.mark.parametrize("limit", [120, 30])
def test_a_stalled_hive_replaces_both_clients_and_helpers(
    monkeypatch: pytest.MonkeyPatch, isolated: None, limit: int
) -> None:
    clock = [0.0]
    if limit != 120:
        monkeypatch.setenv("AGENTIHOOKS_HIVE_RECONNECT_SECONDS", str(limit))
    first, waiter, second = Mock(), Mock(), Mock()
    connect = Mock(side_effect=[(first, waiter), (second, second)])
    helpers = Mock()
    sleep = Mock()

    def wait(*args: object, **kwargs: object) -> None:
        clock[0] += limit + 1
        raise StateConflict("timer conflict")

    monkeypatch.setattr(daemon, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(daemon_failures, "time", daemon.time)
    monkeypatch.setattr(daemon, "_keep_helpers", helpers)
    monkeypatch.setattr(daemon, "beat", Mock(side_effect=[StateConflict("lost"), KeyboardInterrupt]))
    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(connect)
    assert connect.call_count == 2
    first.close.assert_called_once_with()
    waiter.close.assert_called_once_with()
    assert helpers.call_args_list[0].args[1][-1].is_set()
    assert helpers.call_args_list[0].args[0] is not helpers.call_args_list[1].args[0]
    assert helpers.call_args_list[1].args[1][:2] == (second, second)
    sleep.assert_called_once_with(1)


@pytest.mark.feature("hive-beat-reconnect")
def test_backoff_never_exceeds_the_reconnect_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = Mock()
    monkeypatch.setenv("AGENTIHOOKS_HIVE_RECONNECT_SECONDS", "3")
    monkeypatch.setattr(daemon, "time", SimpleNamespace(sleep=sleep))
    daemon._back_off(StateConflict("lost"), 10)
    sleep.assert_called_once_with(3)


@pytest.mark.feature("hive-recoverable-writes")
@pytest.mark.wall_clock
def test_daemon_beats_twice_when_the_scheduler_conflicts(monkeypatch: pytest.MonkeyPatch, isolated: None) -> None:
    from scripts.scheduler import core, process_timer

    store = Mock()
    store.get.return_value = None
    store.create.side_effect = store.update.side_effect = StateConflict("conflict")
    beat = Mock(side_effect=[None, KeyboardInterrupt])
    monkeypatch.setattr(daemon, "_keep_helpers", Mock())
    monkeypatch.setattr(daemon, "beat", beat)
    monkeypatch.setattr(daemon, "BEAT_SECONDS", 0.2)
    monkeypatch.setattr(daemon, "WAKE_SLACK_S", 0.02)
    monkeypatch.setattr(process_timer, "_retry_at", 0.0)
    monkeypatch.setattr(core, "CHANGE_SECONDS", 0.02)
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (Mock(), store))
    assert beat.call_count == 2
    assert store.create.called
    assert time.monotonic() - started < 2 * daemon.BEAT_SECONDS


@pytest.mark.feature("hive-beat-reconnect")
def test_a_write_failure_after_the_heartbeat_keeps_the_connection(
    monkeypatch: pytest.MonkeyPatch, isolated: None
) -> None:
    client = Mock()
    clock = [0.0]
    connect = Mock(side_effect=[(client, client), KeyboardInterrupt])
    join = Mock(side_effect=exceptions.ResponseError("late refusal"))
    backoff = Mock()

    def wait(delay: float, state: object, timeout: float) -> None:
        clock[0] += 15
        if clock[0] >= 60:
            raise KeyboardInterrupt

    monkeypatch.setenv(daemon.RECONNECT_ENV, "30")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "local")
    monkeypatch.setattr(daemon, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))
    monkeypatch.setattr(daemon, "_keep_helpers", Mock())
    monkeypatch.setattr(daemon, "_back_off", backoff)
    monkeypatch.setattr(daemon, "_executions", Mock(return_value={}))
    monkeypatch.setattr(daemon, "fence", Mock(return_value=False))
    monkeypatch.setattr(daemon, "observe", Mock(return_value={"slots": [], "interactive": {}, "repos": []}))
    monkeypatch.setattr(daemon, "adopt_caps", Mock())
    monkeypatch.setattr(daemon, "_rejoin", Mock())
    monkeypatch.setattr(daemon.registry, "join", join)
    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(connect)
    connect.assert_called_once_with()
    backoff.assert_not_called()
    assert join.call_count == 4
