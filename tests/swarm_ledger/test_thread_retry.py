import threading
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from scripts.scheduler import process_timer
from scripts.swarm_ledger import ledger_server

pytestmark = pytest.mark.unit

UNRESOLVED = RedisConnectionError(
    "Error -3 connecting to swarm-internal.homeofanton.com:6379. Temporary failure in name resolution."
)


class Stop(BaseException):
    pass


@pytest.fixture
def quiet_watch(monkeypatch):
    monkeypatch.setattr(ledger_server, "sample_streams", lambda: None)
    monkeypatch.setattr(ledger_server.ledger_bin, "tidy", lambda: None)
    monkeypatch.setattr(ledger_server, "reloading", lambda *args: False)
    monkeypatch.setattr(ledger_server, "metrics_journal", lambda *args: None)
    monkeypatch.setattr(ledger_server.HUB, "watched", lambda: [])


@pytest.mark.parametrize("loop", ["follow_shared", "watch_ledgers"])
def test_a_thread_recovers_after_the_first_redis_connect_fails_on_name_resolution(
    quiet_watch: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], loop: str
) -> None:
    import time
    from types import SimpleNamespace
    from typing import NoReturn

    clock = [time.monotonic()]
    connects: list[float] = []
    slept: list[float] = []
    backoff: list[float] = []

    def timer(*args: object, **kwargs: object) -> NoReturn:
        connects.append(clock[0])
        if len(connects) == 1:
            raise UNRESOLVED
        raise Stop

    def wait(seconds: float) -> None:
        slept.append(seconds)
        clock[0] += 61

    monkeypatch.setattr(ledger_server, "SCHEDULER_UNAVAILABLE", threading.Event())
    monkeypatch.setattr(process_timer, "_retry_at", 0.0)
    monkeypatch.setattr(process_timer, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(process_timer, "Event", lambda: SimpleNamespace(wait=wait))
    monkeypatch.setattr(process_timer, "Timer", timer)
    with pytest.raises(Stop):
        ledger_server.retrying(getattr(ledger_server, loop), sleep=backoff.append)()
    assert len(connects) == 2 and connects[1] - connects[0] == 61
    assert slept == pytest.approx([ledger_server.FOLLOW_S if loop == "follow_shared" else 2.0])
    assert not backoff
    assert not ledger_server.SCHEDULER_UNAVAILABLE.is_set()
    assert "stopped, retrying" not in capsys.readouterr().err


def test_the_retry_backoff_doubles_up_to_thirty_seconds():
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 7:
            raise Stop

    def fails():
        raise UNRESOLVED

    with pytest.raises(Stop):
        ledger_server.retrying(fails, sleep=sleep)()
    assert slept == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0]


def test_the_runner_sleeps_by_default_between_attempts():
    runs = []

    def fails_once():
        runs.append(1)
        if len(runs) == 1:
            raise UNRESOLVED
        raise Stop

    with pytest.raises(Stop):
        ledger_server.retrying(fails_once, first=0.01)()
    assert runs == [1, 1]


def test_a_loop_that_returns_ends_the_runner_without_waiting():
    runs = []

    def returns():
        runs.append(1)
        return "ended"

    runner = ledger_server.retrying(returns, sleep=lambda seconds: pytest.fail(f"slept {seconds}"))
    assert runner() == "ended"
    assert runs == [1]


def test_the_shared_server_runs_watch_and_follow_under_the_retrying_runner(monkeypatch, tmp_path):
    monkeypatch.setattr(ledger_server.core, "LEDGER_DIR", tmp_path)
    monkeypatch.setattr(ledger_server, "PIDFILE", tmp_path / ".server.pid")
    monkeypatch.setattr(ledger_server.storage, "shared", lambda: True)
    monkeypatch.setattr(ledger_server, "ThreadingHTTPServer", Mock())
    monkeypatch.setattr(ledger_server.threading, "Thread", Mock())
    monkeypatch.setattr("scripts.swarm_ledger.outbox_host.running", lambda repository: nullcontext())
    ledger_server.serve()
    targets = [call.kwargs["target"] for call in ledger_server.threading.Thread.call_args_list]
    assert [targets[0].__wrapped__, targets[3].__wrapped__] == [
        ledger_server.watch_ledgers,
        ledger_server.follow_shared,
    ]
