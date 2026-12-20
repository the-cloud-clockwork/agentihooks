import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from redis import exceptions

from scripts.events.bus import StateConflict
from scripts.scheduler import core, process_timer

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def reset_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process_timer, "_retry_at", 0.0)
    monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_STATE_BACKEND", "redis")


@pytest.mark.feature("process-timer-local-wait")
@pytest.mark.parametrize("error", [StateConflict, OSError, exceptions.TimeoutError, exceptions.ConnectionError])
@pytest.mark.parametrize("stage", ["create", "wait", "close"])
def test_failed_timer_waits_only_the_time_left(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception], stage: str
) -> None:
    from unittest.mock import MagicMock

    timer = MagicMock()
    clock = [10.0]
    local = Mock()

    def fail(*args: object, **kwargs: object) -> None:
        clock[0] += 0.25
        raise error("store down")

    action = {
        "create": timer,
        "wait": timer.return_value.__enter__.return_value.wait,
        "close": timer.return_value.__exit__,
    }
    action[stage].side_effect = fail
    monkeypatch.setattr(process_timer, "Timer", timer)
    monkeypatch.setattr(process_timer, "Event", lambda: local)
    monkeypatch.setattr(process_timer, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    process_timer.wait(10, timeout=1)
    local.wait.assert_called_once_with(0.75)


@pytest.mark.feature("process-timer-local-wait")
def test_failed_create_skips_the_store_for_sixty_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [10.0]
    state = Mock()
    state.get.side_effect = exceptions.ConnectionError("lost")
    monkeypatch.setattr(process_timer, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(core, "time", SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
    local = Mock()
    monkeypatch.setattr(process_timer, "Event", lambda: local)
    process_timer.wait(10, state)
    assert state.get.call_count == 1
    clock[0] += 59
    process_timer.wait(10, state)
    assert state.get.call_count == 1
    clock[0] += 2
    process_timer.wait(10, state)
    assert state.get.call_count == 2
    assert local.wait.call_count == 3


@pytest.mark.feature("process-timer-local-wait")
def test_a_stalled_create_cannot_hold_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    ended = threading.Event()

    def stall(*args: object, **kwargs: object) -> None:
        release.wait(5)
        ended.set()
        raise StateConflict("lost")

    assert process_timer.CREATE_SECONDS == 5
    monkeypatch.setattr(process_timer, "CREATE_SECONDS", 0.05)
    monkeypatch.setattr(process_timer, "Timer", stall)
    started = time.monotonic()
    try:
        process_timer.wait(0.1)
        assert 0.09 <= time.monotonic() - started < 1
        assert not ended.is_set()
    finally:
        release.set()
        assert ended.wait(1)


@pytest.mark.feature("process-timer-local-wait")
def test_ledger_serve_loop_survives_a_conflicting_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import scheduler_state
    from scripts.swarm_ledger import ledger_server

    store = Mock()
    store.get.return_value = None
    store.create.side_effect = store.update.side_effect = StateConflict("contended")
    monkeypatch.setattr(scheduler_state, "open_scheduler_state", lambda bucket: store)
    monkeypatch.setattr(ledger_server, "SCHEDULER_UNAVAILABLE", threading.Event())
    monkeypatch.setattr(core, "CHANGE_SECONDS", 0.02)
    started = time.monotonic()
    ledger_server.scheduled_wait(0.05, timeout=0.05)
    assert 0.04 <= time.monotonic() - started < 1
    assert store.create.called
    assert not ledger_server.SCHEDULER_UNAVAILABLE.is_set()
