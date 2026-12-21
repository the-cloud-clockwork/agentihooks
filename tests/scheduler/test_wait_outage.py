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
@pytest.mark.parametrize("stage", ["create", "wait"])
def test_failed_timer_waits_only_the_time_left(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception], stage: str
) -> None:
    from unittest.mock import MagicMock

    timer = MagicMock()
    timer.return_value.__enter__.return_value.closed = False
    clock = [10.0]
    local = Mock()

    def fail(*args: object, **kwargs: object) -> None:
        clock[0] += 0.25
        raise error("store down")

    action = {
        "create": timer,
        "wait": timer.return_value.__enter__.return_value.wait,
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
@pytest.mark.wall_clock
def test_a_stalled_create_cannot_hold_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    ended = threading.Event()
    workers: list[threading.Thread] = []

    def stall(*args: object, **kwargs: object) -> None:
        workers.append(threading.current_thread())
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
        expiry = process_timer._retry_at
        assert expiry > time.monotonic()
    finally:
        release.set()
        assert ended.wait(1)
        (worker,) = workers
        worker.join(timeout=1)
    assert not worker.is_alive()
    assert process_timer._retry_at == expiry


@pytest.mark.feature("process-timer-local-wait")
@pytest.mark.wall_clock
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


@pytest.mark.feature("process-timer-normal-deadline")
@pytest.mark.wall_clock
@pytest.mark.parametrize("timeout", [0.2, None])
def test_a_quiet_timer_reaches_its_deadline_without_putting_the_store_on_cooldown(
    monkeypatch: pytest.MonkeyPatch, timeout: float | None
) -> None:
    from unittest.mock import MagicMock

    release = threading.Event()
    closed = threading.Event()
    timer = MagicMock()
    timer.return_value.__enter__.return_value.closed = False
    store = Mock()
    left: list[float] = []

    def never_rings(bound: float) -> None:
        left.append(bound)
        release.wait(3)

    def closing(*args: object) -> None:
        closed.set()

    timer.return_value.__enter__.return_value.wait.side_effect = never_rings
    timer.return_value.__exit__.side_effect = closing
    monkeypatch.setattr(process_timer, "Timer", timer)
    started = time.monotonic()
    try:
        process_timer.wait(0.2, store, timeout)
        assert 0.18 <= time.monotonic() - started < 1
        assert 0 < left[0] < 0.2
        assert process_timer._retry_at == 0
    finally:
        release.set()
        assert closed.wait(1)
    process_timer.wait(0.2, store, timeout)
    assert timer.call_count == 2
    assert timer.call_args.kwargs["state"] is store
    assert process_timer._retry_at == 0


@pytest.mark.feature("process-timer-normal-deadline")
@pytest.mark.wall_clock
@pytest.mark.parametrize("failure", [False, True])
def test_an_early_ring_releases_the_wait_before_close_and_only_a_failed_close_starts_cooldown(
    monkeypatch: pytest.MonkeyPatch, failure: bool
) -> None:
    from unittest.mock import MagicMock

    closing = threading.Event()
    release = threading.Event()
    cooled = threading.Event()
    original = process_timer._cooldown
    timer = MagicMock()
    timer.return_value.__enter__.return_value.closed = False

    def cooldown() -> None:
        original()
        cooled.set()

    def slow_close(*args: object) -> None:
        closing.set()
        release.wait(3)
        if failure:
            raise exceptions.TimeoutError("close failed")

    timer.return_value.__exit__.side_effect = slow_close
    monkeypatch.setattr(process_timer, "Timer", timer)
    monkeypatch.setattr(process_timer, "_cooldown", cooldown)
    started = time.monotonic()
    try:
        process_timer.wait(2)
        assert closing.wait(1)
        assert time.monotonic() - started < 1
        assert process_timer._retry_at == 0
    finally:
        release.set()
    if failure:
        assert cooled.wait(1)
        assert process_timer._retry_at > time.monotonic()
    else:
        assert not cooled.is_set()


@pytest.mark.feature("process-timer-normal-deadline")
def test_a_timeout_raised_inside_the_timer_starts_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    timer = MagicMock()
    timer.return_value.__enter__.return_value.closed = False
    timer.return_value.__enter__.return_value.wait.side_effect = TimeoutError("store timed out")
    monkeypatch.setattr(process_timer, "Timer", timer)
    process_timer.wait(0.1)
    assert process_timer._retry_at > time.monotonic()
    process_timer.wait(0.1)
    assert timer.call_count == 1


@pytest.mark.feature("process-timer-missing-row")
@pytest.mark.wall_clock
@pytest.mark.parametrize("vanish", ["create", "start"])
def test_a_timer_that_vanishes_cannot_shorten_a_process_wait(monkeypatch: pytest.MonkeyPatch, vanish: str) -> None:
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus

    bus = open_bus(BusConfig())
    state = bus.state("scheduler")
    scheduler = core.Scheduler(state)
    removed: list[str] = []

    def forget() -> None:
        removed.extend(scheduler.document()["entries"])
        scheduler.change(lambda document: document["entries"].clear())

    if vanish == "create":
        create = state.create

        def create_then_drop(key: str, value: bytes) -> int:
            revision = create(key, value)
            forget()
            return revision

        monkeypatch.setattr(state, "create", create_then_drop)
    monkeypatch.setattr(process_timer.service, "ensure_running", forget)
    try:
        started = time.monotonic()
        process_timer.wait(0.2, state)
        assert 0.2 <= time.monotonic() - started < 1
        assert len(removed) == 1
        assert process_timer._retry_at == 0
    finally:
        bus.close()


@pytest.mark.feature("process-timer-normal-deadline")
def test_a_late_timer_gets_five_fresh_seconds_to_retire(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus
    from scripts.events.state import WRITE_DEADLINE

    bus = open_bus(BusConfig())
    state = bus.state("scheduler")
    active = core.Scheduler(state)
    now = [10.0]
    local = Mock()
    deadlines: list[float] = []
    close = process_timer.Timer.close

    def late() -> None:
        now[0] += 6

    def retire(timer: process_timer.Timer) -> None:
        deadlines.append(WRITE_DEADLINE.get() - now[0])
        close(timer)

    clock = SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0])
    monkeypatch.setattr(process_timer, "time", clock)
    monkeypatch.setattr(core, "time", clock)
    monkeypatch.setattr(process_timer, "Event", lambda: local)
    monkeypatch.setattr(process_timer.service, "ensure_running", late)
    monkeypatch.setattr(process_timer.Timer, "close", retire)
    try:
        process_timer.wait(10, state)
        assert deadlines == [5]
        local.wait.assert_called_once_with(4)
        document = active.document()
        (entry,) = document["entries"].values()
        assert entry["state"] == "cancelled"
        assert document["retired"] == {entry["id"]: True}
    finally:
        bus.close()
