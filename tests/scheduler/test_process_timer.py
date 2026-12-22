import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import process_timer
from scripts.scheduler.core import Scheduler

pytestmark = pytest.mark.unit


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A clock only the sleeps of a wait move, and what each of them asked for."""
    found = SimpleNamespace(now=100.0, naps=[])

    def nap(seconds: float) -> None:
        found.naps.append(seconds)
        found.now += seconds

    async def nap_async(seconds: float) -> None:
        nap(seconds)

    async def here(call):
        return call()

    monkeypatch.setattr(process_timer, "time", SimpleNamespace(monotonic=lambda: found.now))
    monkeypatch.setattr(process_timer, "Event", lambda: SimpleNamespace(wait=nap))
    monkeypatch.setattr(process_timer, "asyncio", SimpleNamespace(sleep=nap_async, to_thread=here))
    return found


@pytest.fixture
def ensure(monkeypatch: pytest.MonkeyPatch) -> Mock:
    found = Mock(return_value=False)
    monkeypatch.setattr(process_timer.service, "ensure_running", found)
    return found


async def _wait(asynchronous: bool, delay: float) -> None:
    if asynchronous:
        await process_timer.async_wait(delay)
    else:
        process_timer.wait(delay)


@pytest.mark.feature("process-timer-local-wait")
@pytest.mark.wall_clock
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_a_wait_opens_no_store(monkeypatch: pytest.MonkeyPatch, ensure: Mock, asynchronous: bool) -> None:
    from scripts.events import scheduler_state
    from scripts.swarm import store

    monkeypatch.setattr(store, "redis_client", lambda *_: pytest.fail("the wait dialled Redis"))
    monkeypatch.setattr(scheduler_state, "open_scheduler_state", lambda bucket: pytest.fail("the wait opened a store"))
    started = time.monotonic()
    await _wait(asynchronous, 0.05)
    assert 0.05 <= time.monotonic() - started < 2
    ensure.assert_called_once_with()


@pytest.mark.feature("process-timer-local-wait")
def test_the_ledger_serve_loop_waits_without_the_scheduler_store(
    monkeypatch: pytest.MonkeyPatch, clock: SimpleNamespace, ensure: Mock
) -> None:
    from scripts.events import scheduler_state
    from scripts.swarm_ledger import ledger_server

    monkeypatch.setattr(scheduler_state, "open_scheduler_state", lambda bucket: pytest.fail("the wait opened a store"))
    ledger_server.scheduled_wait(0.25, timeout=0.25)
    assert clock.naps == [0.25]
    assert not ledger_server.SCHEDULER_UNAVAILABLE.is_set()


@pytest.mark.feature("process-timer-normal-deadline")
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_a_long_wait_looks_at_the_scheduler_every_thirty_seconds(
    clock: SimpleNamespace, ensure: Mock, asynchronous: bool
) -> None:
    await _wait(asynchronous, 70)
    assert clock.naps == [30, 30, 10]
    assert ensure.call_count == 3


@pytest.mark.feature("process-timer-normal-deadline")
@pytest.mark.parametrize(
    ("delay", "timeout", "slept"), [(2, None, [2]), (2, 1, [1]), (2, 3, [2]), (2, -1, []), (0, None, [])]
)
def test_a_wait_ends_at_the_earlier_of_its_delay_and_its_bound(
    clock: SimpleNamespace, ensure: Mock, delay: float, timeout: float | None, slept: list[float]
) -> None:
    process_timer.wait(delay, timeout=timeout)
    assert clock.naps == slept
    assert ensure.call_count == len(slept)


@pytest.mark.feature("process-timer-normal-deadline")
def test_a_slow_scheduler_start_counts_into_the_wait(clock: SimpleNamespace, ensure: Mock) -> None:
    starts = iter([6, 16])

    def slow() -> None:
        clock.now += next(starts)

    ensure.side_effect = slow
    process_timer.wait(10)
    assert clock.naps == [4]
    process_timer.wait(12)
    assert clock.naps == [4, 0.0]


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_a_negative_delay_is_refused(clock: SimpleNamespace, ensure: Mock, asynchronous: bool) -> None:
    with pytest.raises(ValueError, match="^delay must not be negative$"):
        await _wait(asynchronous, -1)
    ensure.assert_not_called()


@pytest.mark.feature("process-timer-missing-row")
def test_a_scheduler_that_cannot_start_shortens_no_wait(clock: SimpleNamespace, ensure: Mock) -> None:
    ensure.side_effect = PermissionError("cache folder")
    process_timer.wait(40)
    assert clock.naps == [30, 10]
    ensure.side_effect = RuntimeError("scheduler bug")
    with pytest.raises(RuntimeError, match="scheduler bug"):
        process_timer.wait(1)


@pytest.mark.parametrize("deployment", ["cloud", "local"])
def test_member_timer_writes_only_its_writable_subtree(monkeypatch: pytest.MonkeyPatch, deployment: str) -> None:
    from fnmatch import fnmatchcase

    import fakeredis

    from scripts.hive.auth import _acl_keys
    from scripts.scheduler.core import bucket

    redis = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", deployment)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    assert bucket() == ("scheduler-member" if deployment != "local" else "scheduler")
    scheduler = Scheduler(RedisStateStore(redis, bucket()))
    entry = scheduler.timer(owner="member", payload="due", delay=15)
    entry.start()
    if deployment != "local":
        writable = [pattern[1:] for pattern in _acl_keys("member") if pattern.startswith("~")]
        assert redis.keys("*")
        assert all(any(fnmatchcase(key, pattern) for pattern in writable) for key in redis.keys("*"))
    assert scheduler.run_due(now=entry.record["due"]) == 1


def test_member_grants_still_refuse_shared_scheduler_writes() -> None:
    from fnmatch import fnmatchcase

    from scripts.hive.auth import _acl_keys

    shared = RedisStateStore(None, "scheduler")
    writable = [pattern[1:] for pattern in _acl_keys("member") if pattern.startswith("~")]
    assert not any(fnmatchcase(key, pattern) for key in (shared._current, shared._revision) for pattern in writable)
    other = RedisStateStore(None, "scheduler-other")
    assert not any(fnmatchcase(other._current, pattern) for pattern in writable)


def test_controller_namespace_changes_only_in_hosted_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks._redis import redis_key
    from scripts.swarm.keyspace import ROOT

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "cloud")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    assert Scheduler(None, machine="worker").key("entries") == f"{ROOT}:scheduler:worker:entries"
    assert Scheduler(None, machine="worker").name("entries") == f"{ROOT}.scheduler.worker.entries"
    monkeypatch.delenv("AGENTIHOOKS_DEPLOYMENT")
    assert Scheduler(None, machine="worker").key("entries") == redis_key("scheduler", "worker:entries")


def test_member_identity_does_not_change_host_keys_in_local_or_default_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks._redis import redis_key
    from scripts.scheduler.core import bucket

    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.delenv("AGENTIHOOKS_DEPLOYMENT", raising=False)
    assert Scheduler(None, machine="worker").key("entries") == redis_key("scheduler", "worker:entries")
    assert bucket() == "scheduler"
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    assert Scheduler(None, machine="worker").key("entries") == redis_key("scheduler", "worker:entries")
    assert bucket() == "scheduler"


def test_member_schedules_while_shared_writes_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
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
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "cloud")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    entry = Scheduler(RedisStateStore(member, bucket())).timer(owner="member", payload="due", delay=0)
    entry.start()
    assert Scheduler(RedisStateStore(admin, bucket())).run_due(now=entry.record["due"]) == 1
    assert entry.state == "fired"
    with pytest.raises(NoPermissionError):
        member.hset(RedisStateStore(admin, "scheduler")._current, "forbidden", json.dumps({"revision": 1, "value": ""}))
