import json
import threading
import time
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import process_timer
from scripts.scheduler.core import ABANDONED_S, Scheduler

pytestmark = pytest.mark.unit
MAX_POLLS = 200


@pytest.fixture
def redis():
    import fakeredis

    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture
def state(redis):
    return RedisStateStore(redis, "scheduler")


@pytest.fixture(autouse=True)
def quick_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process_timer, "_retry_at", 0.0)
    monkeypatch.setattr(process_timer, "POLL_S", 0.01)

    class BoundedEvent(threading.Event):
        polls = 0

        def wait(self, timeout: float | None = None) -> bool:
            self.polls += 1
            if self.polls > MAX_POLLS:
                pytest.fail(f"still polling after {MAX_POLLS} polls")
            return super().wait(timeout)

    monkeypatch.setattr(process_timer, "Event", BoundedEvent)


def _starts():
    started = Mock()
    started.side_effect = lambda: started.call_count > MAX_POLLS and pytest.fail(f"restarted {MAX_POLLS} times")
    return started


def test_wait_is_released_by_the_scheduler_signal(state, monkeypatch):
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    with process_timer.Timer(2, state=state) as timer:
        entry = timer.entry
        assert entry.record["delay"] == 2
        assert entry.record["owner"] == "process"
        assert entry.record["state"] == "active"
        assert entry.record["slots"] == []
        scheduler = Scheduler(state)
        assert scheduler.run_due(now=entry.record["due"] - 1) == 0
        assert entry.state == "active"
        assert scheduler.run_due(now=entry.record["due"]) == 1
        timer.wait()
    assert entry.state == "cancelled"
    process_timer.service.ensure_running.assert_called_once_with()


class _Entry:
    def __init__(self, fired_after: int):
        self.reads, self.fired_after = 0, fired_after

    @property
    def state(self):
        self.reads += 1
        return "fired" if self.reads > self.fired_after else "active"


def _bare_timer(entry):
    from threading import Event

    timer = process_timer.Timer.__new__(process_timer.Timer)
    timer.entry, timer.cancelled = entry, Event()
    return timer


def test_a_wait_with_no_ring_by_its_recheck_starts_the_scheduler_again(monkeypatch):
    timer = _bare_timer(_Entry(fired_after=40))
    ensure = Mock(side_effect=lambda: timer.entry.reads or pytest.fail("restarted before any read"))
    monkeypatch.setattr(process_timer.service, "ensure_running", ensure)
    monkeypatch.setattr(process_timer, "RECHECK_S", 0.03)
    timer.wait()
    assert timer.entry.reads == 41
    assert ensure.call_count >= 1


def test_a_bounded_wait_with_no_ring_returns_at_its_deadline(monkeypatch):
    ensure = Mock()
    monkeypatch.setattr(process_timer.service, "ensure_running", ensure)
    timer = _bare_timer(_Entry(fired_after=10**9))
    assert timer.wait(timeout=0.1) is None
    ensure.assert_not_called()


@pytest.mark.wall_clock
def test_a_bounded_wait_with_no_ring_takes_its_deadline(monkeypatch):
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    timer = _bare_timer(_Entry(fired_after=10**9))
    started = time.monotonic()
    timer.wait(timeout=0.1)
    assert 0.1 <= time.monotonic() - started < process_timer.RECHECK_S


def test_a_removed_entry_ends_the_wait():
    class Gone:
        @property
        def state(self):
            raise KeyError("gone")

    _bare_timer(Gone()).wait(timeout=5)


def _frozen_wait(monkeypatch, timer):
    monkeypatch.setattr(process_timer.time, "monotonic", lambda: 10.0)
    monkeypatch.setattr(process_timer.service, "ensure_running", lambda: pytest.fail("restarted the scheduler"))
    monkeypatch.setattr(timer.cancelled, "wait", lambda timeout: pytest.fail(f"waited {timeout}"))
    timer.wait(timeout=5)


def test_a_removed_entry_ends_the_wait_without_sleeping(monkeypatch):
    class Gone:
        @property
        def state(self):
            raise KeyError("gone")

    _frozen_wait(monkeypatch, _bare_timer(Gone()))


def test_a_rung_timer_ends_the_wait_without_sleeping(monkeypatch):
    timer = _bare_timer(_Entry(fired_after=0))
    _frozen_wait(monkeypatch, timer)
    assert timer.entry.reads == 1


def test_an_active_timer_sleeps_until_its_recheck(monkeypatch):
    timer = _bare_timer(_Entry(fired_after=10**9))
    slept = []
    monkeypatch.setattr(process_timer.time, "monotonic", lambda: 10.0 + len(slept))
    monkeypatch.setattr(process_timer.service, "ensure_running", lambda: pytest.fail("restarted the scheduler"))
    monkeypatch.setattr(timer.cancelled, "wait", slept.append)
    timer.wait(timeout=2)
    assert slept == [process_timer.POLL_S, process_timer.POLL_S]


def test_the_recheck_never_passes_the_deadline():
    assert process_timer._recheck(None, 10.0) == process_timer.RECHECK_S
    assert process_timer._recheck(12.5, 10.0) == 2.5
    assert process_timer._recheck(10.5, 10.0) == 0.5
    assert process_timer._recheck(5.0, 10.0) == 0.0


def test_a_bounded_wait_reaches_its_deadline_on_one_clock_reading(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(process_timer.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(process_timer.service, "ensure_running", lambda: pytest.fail("restarted the scheduler"))
    timer = _bare_timer(_Entry(fired_after=10**9))
    monkeypatch.setattr(timer.cancelled, "wait", lambda timeout: clock.__setitem__(0, clock[0] + 1.0))
    timer.wait(timeout=2)
    assert clock == [12.0]


def test_a_timer_entry_carries_its_delay(state, monkeypatch):
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    with process_timer.Timer(2, state=state) as timer:
        assert timer.entry.record["payload"] == '{"delay": 2}'


def test_closing_a_timer_twice_retires_its_entry_once(state, monkeypatch):
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    timer = process_timer.Timer(2, state=state)
    retire = Mock(wraps=timer.entry.scheduler.retire)
    monkeypatch.setattr(timer.entry.scheduler, "retire", retire)

    timer.close()
    timer.close()

    retire.assert_called_once_with(timer.entry.id)
    assert timer.closed
    assert timer.entry.state == "cancelled"
    assert timer.entry.scheduler.document()["retired"][timer.entry.id] is True


@pytest.mark.feature("controller-bus-wait-survives")
def test_tick_wait_survives_retiring_a_dropped_abandoned_timer(
    state: RedisStateStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from types import SimpleNamespace

    from scripts.swarm import controller

    clock = [time.monotonic()]
    fallback = Mock()
    fallback.is_set.return_value = False
    monkeypatch.setattr(process_timer, "Event", lambda: fallback)
    monkeypatch.setattr(process_timer, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(process_timer, "_retry_at", 0.0)
    timer_state = state
    real_timer = process_timer.Timer
    timers: list[process_timer.Timer] = []
    local_wait = Mock()
    retired = threading.Event()
    close = real_timer.close

    def finish(timer: process_timer.Timer) -> None:
        close(timer)
        if len(timers) == 2 and timer is timers[1]:
            retired.set()

    monkeypatch.setattr(real_timer, "close", finish)

    def timer(delay: float, *, state: object = None) -> process_timer.Timer:
        assert state is None
        result = real_timer(delay, state=timer_state)
        timers.append(result)
        result.entry.scheduler.update(result.entry.id, lambda entry: entry.update(state="fired"))
        if len(timers) == 1:
            result.entry.scheduler.run_due(now=result.entry.record["due"] + ABANDONED_S + 1)
            assert result.entry.scheduler.records() == []
            clock[0] += 0.5
        return result

    monkeypatch.setattr(process_timer.service, "ensure_running", Mock(return_value=True))
    monkeypatch.setattr(process_timer, "Timer", timer)
    monkeypatch.setattr(controller, "sleep", local_wait)

    controller._tick_wait(2.5)
    controller._tick_wait(3.5)

    assert len(timers) == 2
    assert retired.wait(2)
    assert timers[0].closed
    assert timers[1].entry.state == "cancelled"
    local_wait.assert_not_called()
    fallback.wait.assert_called_once_with(2.0)
    assert "waiting on the local clock" not in capsys.readouterr().err


def test_wait_passes_its_bound_to_the_timer(state: RedisStateStore, monkeypatch: pytest.MonkeyPatch) -> None:
    bounds: list[float] = []
    closed = threading.Event()
    close = process_timer.Timer.close

    def finish(timer: process_timer.Timer) -> None:
        close(timer)
        closed.set()

    def record_bound(timer: process_timer.Timer, timeout: float | None = None) -> None:
        assert timeout is not None
        bounds.append(timeout)

    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    monkeypatch.setattr(process_timer.Timer, "close", finish)
    monkeypatch.setattr(process_timer.Timer, "wait", record_bound)
    process_timer.wait(2, state=state, timeout=3)
    assert closed.wait(2)
    assert len(bounds) == 1 and 0 < bounds[0] <= 3


def test_interruption_cancels_the_timer(state, monkeypatch):
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    with pytest.raises(KeyboardInterrupt), process_timer.Timer(3, state=state) as timer:
        raise KeyboardInterrupt
    assert timer.entry.state == "cancelled"
    assert Scheduler(state).run_due(now=timer.entry.record["due"]) == 0


def test_a_timer_without_a_store_opens_the_scheduler_bucket(state, monkeypatch):
    from scripts.events import scheduler_state
    from scripts.swarm import store

    opened = []
    monkeypatch.setattr(store, "redis_client", lambda *_: pytest.fail("the timer dialled Redis"))
    monkeypatch.setattr(scheduler_state, "open_scheduler_state", lambda bucket: opened.append(bucket) or state)
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    with process_timer.Timer(0) as timer:
        Scheduler(state).run_due(now=timer.entry.record["due"])
        timer.wait()
    assert opened == ["scheduler"]


async def test_async_wait_cancels_its_timer_and_unblocks_its_worker(state, monkeypatch):
    import asyncio

    started = asyncio.Event()
    timers = []
    original = process_timer.Timer

    def timer(delay):
        result = original(delay, state=state)
        timers.append(result)
        started.set()
        return result

    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    monkeypatch.setattr(process_timer, "Timer", timer)
    task = asyncio.create_task(process_timer.async_wait(60))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert timers[0].cancelled.is_set()
    assert timers[0].entry.state == "cancelled"


@pytest.mark.parametrize("deployment", ["cloud", "local"])
def test_member_timer_writes_only_its_writable_subtree(redis, monkeypatch, deployment):
    from fnmatch import fnmatchcase

    from scripts.hive.auth import _acl_keys
    from scripts.scheduler.core import bucket

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", deployment)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    assert bucket() == ("scheduler-member" if deployment != "local" else "scheduler")
    state = RedisStateStore(redis, bucket())
    with process_timer.Timer(15, state=state) as timer:
        if deployment != "local":
            writable = [pattern[1:] for pattern in _acl_keys("member") if pattern.startswith("~")]
            assert redis.keys("*")
            assert all(any(fnmatchcase(key, pattern) for pattern in writable) for key in redis.keys("*"))
        Scheduler(state).run_due(now=timer.entry.record["due"])
        timer.wait()


def test_member_grants_still_refuse_shared_scheduler_writes(redis):
    from fnmatch import fnmatchcase

    from scripts.hive.auth import _acl_keys

    shared = RedisStateStore(redis, "scheduler")
    writable = [pattern[1:] for pattern in _acl_keys("member") if pattern.startswith("~")]
    assert not any(fnmatchcase(key, pattern) for key in (shared._current, shared._revision) for pattern in writable)
    other = RedisStateStore(redis, "scheduler-other")
    assert not any(fnmatchcase(other._current, pattern) for pattern in writable)


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_wait_helpers_consume_and_close_a_fired_timer(
    state: RedisStateStore, monkeypatch: pytest.MonkeyPatch, asynchronous: bool
) -> None:
    timers: list[process_timer.Timer] = []
    original = process_timer.Timer
    closed = threading.Event()
    close = original.close

    def finish(timer: process_timer.Timer) -> None:
        close(timer)
        closed.set()

    monkeypatch.setattr(original, "close", finish)

    def timer(delay: float, **given: object) -> process_timer.Timer:
        assert given.get("state") is None
        result = original(delay, state=state)
        timers.append(result)
        Scheduler(state).run_due(now=result.entry.record["due"])
        return result

    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    monkeypatch.setattr(process_timer, "Timer", timer)
    if asynchronous:
        await process_timer.async_wait(2)
    else:
        process_timer.wait(2)
    assert closed.wait(2)
    assert len(timers) == 1
    assert timers[0].entry.record["delay"] == 2
    assert timers[0].entry.state == "cancelled"


def test_wait_on_a_given_store_opens_none(state, monkeypatch):
    from scripts.events import state as states

    original = process_timer.Timer.wait

    def fired(timer, timeout=None):
        Scheduler(state).run_due(now=timer.entry.record["due"])
        original(timer, timeout)

    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    monkeypatch.setattr(states, "open_state", Mock(side_effect=AssertionError("opened its own store")))
    monkeypatch.setattr(process_timer.Timer, "wait", fired)
    process_timer.wait(2, state=state)


def test_controller_namespace_changes_only_in_hosted_mode(monkeypatch):
    from hooks._redis import redis_key
    from scripts.swarm.keyspace import ROOT

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "cloud")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    assert Scheduler(None, machine="worker").key("entries") == f"{ROOT}:scheduler:worker:entries"
    assert Scheduler(None, machine="worker").name("entries") == f"{ROOT}.scheduler.worker.entries"
    monkeypatch.delenv("AGENTIHOOKS_DEPLOYMENT")
    assert Scheduler(None, machine="worker").key("entries") == redis_key("scheduler", "worker:entries")


def test_member_identity_does_not_change_host_keys_in_local_or_default_mode(monkeypatch):
    from hooks._redis import redis_key
    from scripts.scheduler.core import bucket

    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.delenv("AGENTIHOOKS_DEPLOYMENT", raising=False)
    assert Scheduler(None, machine="worker").key("entries") == redis_key("scheduler", "worker:entries")
    assert bucket() == "scheduler"
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    assert Scheduler(None, machine="worker").key("entries") == redis_key("scheduler", "worker:entries")
    assert bucket() == "scheduler"


def test_simultaneous_process_timers_ring_independently(state, monkeypatch):
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    with process_timer.Timer(0, state=state) as first, process_timer.Timer(60, state=state) as second:
        assert first.entry.id != second.entry.id
        Scheduler(state).run_due(now=first.entry.record["due"])
        first.wait()
        assert second.entry.state == "active"
        assert second.wait(timeout=0.05) is None


def test_process_timer_records_are_bounded_across_repeated_waits(state, monkeypatch):
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    scheduler = Scheduler(state)
    for _ in range(20):
        with process_timer.Timer(0, state=state) as timer:
            scheduler.run_due(now=timer.entry.record["due"])
            timer.wait()
        scheduler.run_due()
        assert scheduler.document()["entries"] == {}
        assert scheduler.document()["retired"] == {}


def test_a_scheduler_that_cannot_start_leaves_no_timer_behind(state, monkeypatch):
    def unwritable():
        raise PermissionError("cache folder")

    monkeypatch.setattr(process_timer.service, "ensure_running", unwritable)
    scheduler = Scheduler(state)
    with pytest.raises(PermissionError):
        process_timer.Timer(5, state=state)
    assert len(scheduler.document()["retired"]) == 1
    scheduler.run_due()
    assert scheduler.document()["entries"] == {}


def test_a_fired_timer_survives_a_paused_consumer(state, monkeypatch):
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    with process_timer.Timer(0, state=state) as timer:
        Scheduler(state).run_due(now=timer.entry.record["due"])
        now = time.time()
        monkeypatch.setattr(time, "time", lambda: now + 120)
        timer.wait()
        assert timer.entry.state == "fired"


def test_member_schedules_and_consumes_while_shared_writes_are_refused(monkeypatch):
    import fakeredis
    from redis.exceptions import NoPermissionError

    from scripts.hive import auth
    from scripts.scheduler.core import bucket

    server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=server, decode_responses=True)
    admin.acl_setuser(
        "hive-member",
        enabled=True,
        nopass=True,
        categories=auth.ACL_CATEGORIES,
        keys=auth._acl_keys("member"),
        channels=auth.ACL_PATTERNS,
    )
    member = fakeredis.FakeRedis(server=server, decode_responses=True, username="hive-member")
    member.auth("", username="hive-member")
    assert member.acl_whoami() == "hive-member"
    shared = RedisStateStore(admin, "scheduler")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "cloud")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.setattr(process_timer.service, "ensure_running", _starts())
    with process_timer.Timer(0, state=RedisStateStore(member, bucket())) as timer:
        assert Scheduler(RedisStateStore(admin, bucket())).run_due(now=timer.entry.record["due"]) == 1
        timer.wait()
        assert timer.entry.state == "fired"
    Scheduler(RedisStateStore(admin, bucket())).run_due()
    with pytest.raises(NoPermissionError):
        member.hset(shared._current, "forbidden", json.dumps({"revision": 1, "value": ""}))
