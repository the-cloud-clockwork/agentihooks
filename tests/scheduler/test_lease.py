import json
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import RedisStateStore

pytestmark = pytest.mark.unit


@pytest.fixture
def state():
    import fakeredis

    return RedisStateStore(fakeredis.FakeRedis(decode_responses=True), "scheduler")


class InlineThread:
    def __init__(self, *, target, args, daemon):
        self.target, self.args = target, args
        assert daemon is True
        self.joined = False

    def start(self):
        self.target(*self.args)

    def join(self):
        self.joined = True


def kept(state: RedisStateStore) -> dict[str, Any]:
    entry = state.get("proof.lock")
    assert entry is not None
    return json.loads(entry.value)


@pytest.mark.parametrize("lose_ownership", [False, True])
def test_dispatch_lease_renews_until_stopped_and_joins_before_release(monkeypatch, state, lose_ownership):
    from scripts.scheduler import lease

    stopped = Mock(spec=Event)
    stopped.wait.side_effect = [False, True]
    renewed = []
    renew = lease.renew

    def counted(store, held, **kwargs):
        renewed.append(held.token)
        if lose_ownership:
            raise lease.LostLock("scheduler lost its dispatch lock")
        renew(store, held, **kwargs)

    monkeypatch.setattr(lease, "Event", lambda: stopped)
    monkeypatch.setattr(lease, "Thread", InlineThread)
    monkeypatch.setattr(lease, "renew", counted)
    with lease.dispatch_lock(state, "proof.lock") as held:
        lease.verify_lease(state, held)
        stopped.set.assert_not_called()
    assert renewed == [held.token]
    assert stopped.wait.call_args_list[0].args == (lease.RENEW_SECONDS,)
    stopped.set.assert_called_once_with()
    assert "lease" not in json.loads(state.get("proof.lock").value)


def test_renewal_extends_the_expiry_and_a_stale_lease_cannot_renew(state):
    from scripts.scheduler import lease

    held = lease.acquire(state, "proof.lock", now=100.0)
    lease.renew(state, held, now=120.0)
    lease.verify_lease(state, held, now=100.0 + lease.LEASE_SECONDS + 5)
    with pytest.raises(RuntimeError, match="^scheduler lost its dispatch lock$"):
        lease.renew(state, held, now=120.0 + lease.LEASE_SECONDS)


def test_a_conflicted_renewal_renews_again_on_the_next_beat(monkeypatch, state, capsys):
    from scripts.events.bus import StateConflict
    from scripts.scheduler import lease

    held = lease.acquire(state, "proof.lock")
    stopped = Mock(spec=Event)
    stopped.wait.side_effect = [False, False, True]
    calls, renew = [], lease.renew

    def conflicted_once(store, renewed, **kwargs):
        calls.append(renewed.token)
        if len(calls) == 1:
            raise StateConflict("scheduler lease 'proof.lock' kept changing")
        renew(store, renewed, **kwargs)

    monkeypatch.setattr(lease, "renew", conflicted_once)
    lease._renew(state, held, stopped)
    assert calls == [held.token, held.token]
    lease.verify_lease(state, held)
    assert capsys.readouterr() == (
        "",
        "scheduler lease renewal retries next beat: StateConflict: scheduler lease 'proof.lock' kept changing\n",
    )


def test_a_lost_lease_ends_the_renewal_without_another_beat(monkeypatch, state):
    from scripts.scheduler import lease

    held = lease.acquire(state, "proof.lock", now=100.0)
    stopped = Mock(spec=Event)
    stopped.wait.side_effect = [False, False, True]
    lease._renew(state, held, stopped)
    assert stopped.wait.call_count == 1


def test_a_renewal_stamps_its_expiry_at_the_attempt_that_writes(monkeypatch, state):
    from scripts.events.bus import StateConflict
    from scripts.scheduler import lease

    held = lease.acquire(state, "proof.lock", now=100.0, holder=lease.Holder("vm"))
    clock = iter([110.0, 125.0])
    monkeypatch.setattr(lease, "time", SimpleNamespace(time=lambda: next(clock)))
    update, raced = state.update, []

    def conflicted_once(key, value, revision):
        if not raced:
            raced.append(revision)
            raise StateConflict(f"state key {key!r} is not at revision {revision}")
        return update(key, value, revision)

    monkeypatch.setattr(state, "update", conflicted_once)
    lease.renew(state, held)
    assert json.loads(state.get("proof.lock").value)["lease"] == {
        "token": held.token,
        "expires": 125.0 + lease.LEASE_SECONDS,
        "machine": "vm",
        "seat": "",
    }


def test_a_lost_lock_and_a_busy_lock_name_their_own_errors(state):
    from scripts.scheduler import lease

    held = lease.acquire(state, "proof.lock", now=100.0)
    with pytest.raises(lease.Busy, match="^another scheduler is dispatching on this machine$"):
        lease.acquire(state, "proof.lock", now=101.0)
    with pytest.raises(lease.LostLock, match="^scheduler lost its dispatch lock$"):
        lease.verify_lease(state, held, now=100.0 + lease.LEASE_SECONDS)
    assert issubclass(lease.LostLock, RuntimeError) and issubclass(lease.Busy, RuntimeError)


def test_release_leaves_a_successor_lease_in_place(state):
    from scripts.scheduler import lease

    held = lease.acquire(state, "proof.lock", now=100.0)
    successor = lease.acquire(state, "proof.lock", now=100.0 + lease.LEASE_SECONDS)
    lease.release(state, held)
    lease.verify_lease(state, successor, now=100.0 + lease.LEASE_SECONDS + 1)


def test_a_held_wait_retries_until_the_holder_releases(monkeypatch, state):
    from scripts.scheduler import lease

    first = lease.acquire(state, "proof.lock")
    sleeps = []
    monkeypatch.setattr(lease.time, "sleep", lambda seconds: (sleeps.append(seconds), lease.release(state, first)))
    with lease.held(state, "proof.lock", 5) as second:
        lease.verify_lease(state, second)
    assert sleeps == [lease.WAIT_POLL_S]
    with pytest.raises(RuntimeError, match="^another scheduler"):
        with lease.held(state, "proof.lock", 0):
            with lease.held(state, "proof.lock", 0):
                pass


@pytest.mark.parametrize("decode", [False, True])
def test_fenced_dispatch_accepts_both_redis_response_encodings(monkeypatch, decode):
    import fakeredis

    from scripts.scheduler import lease
    from scripts.scheduler.core import Scheduler

    monkeypatch.setattr(lease, "Thread", Mock())
    scheduler = Scheduler(RedisStateStore(fakeredis.FakeRedis(decode_responses=decode), "scheduler"), machine="proof")
    timer = scheduler.timer(owner="operator", payload="notice", delay=1, now=0)
    timer.start(now=0)
    assert scheduler.run_due(now=1) == 1
    assert timer.state == "fired"


def test_an_idle_pass_takes_no_dispatch_lease_and_writes_nothing(monkeypatch, state):
    from scripts.scheduler import lease
    from scripts.scheduler.core import Scheduler

    monkeypatch.setattr(lease, "Thread", Mock())
    scheduler = Scheduler(state, machine="proof")
    scheduler.timer(owner="operator", payload="never started", delay=1, now=0)
    later = scheduler.timer(owner="operator", payload="later", delay=60, now=0)
    later.start(now=0)
    before = state.get(scheduler.name("entries"))
    assert scheduler.run_due(now=30) == 0
    assert state.get(scheduler.name("entries")) == before
    assert scheduler.run_due(now=60) == 1
    assert later.state == "fired"
    assert "lease" not in scheduler.document()


def test_a_busy_pass_reaps_process_timers_abandoned_for_an_hour(monkeypatch, state):
    from scripts.scheduler import lease
    from scripts.scheduler.core import ABANDONED_S, PROCESS_OWNER, Scheduler

    monkeypatch.setattr(lease, "Thread", Mock())
    scheduler = Scheduler(state, machine="proof")
    leaked = scheduler.timer(owner=PROCESS_OWNER, payload="never started", delay=1, now=0)
    fired = scheduler.timer(owner=PROCESS_OWNER, payload="rang", delay=1, now=0)
    fired.start(now=0)
    assert scheduler.run_due(now=1) == 1
    late = ABANDONED_S + 1
    recent = scheduler.timer(owner=PROCESS_OWNER, payload="recent", delay=1, now=late - 1)
    user = scheduler.timer(owner="master@proof", payload="user", delay=1, now=0)
    due = scheduler.timer(owner="operator", payload="due", delay=1, now=late - 1)
    due.start(now=late - 1)
    assert scheduler.run_due(now=late - 1) == 0
    assert {leaked.id, fired.id} <= set(scheduler.document()["entries"])
    assert scheduler.run_due(now=late) == 1
    entries = scheduler.document()["entries"]
    assert leaked.id not in entries and fired.id not in entries
    assert {recent.id, user.id, due.id} <= set(entries)


def test_a_pass_that_loses_its_lease_before_the_reap_reaps_nothing(monkeypatch, state):
    from scripts.scheduler import lease
    from scripts.scheduler.core import Scheduler

    monkeypatch.setattr(lease, "Thread", Mock())
    scheduler = Scheduler(state, machine="proof")
    retired = scheduler.timer(owner="operator", payload="retired", delay=1, now=0)
    scheduler.retire(retired.id)
    due = scheduler.timer(owner="operator", payload="due", delay=1, now=0)
    due.start(now=0)
    deliver = scheduler._deliver

    def lapsing(entry_id, now, held):
        deliver(entry_id, now, held)
        scheduler.change(lambda document: document["lease"].__setitem__("expires", 0))

    monkeypatch.setattr(scheduler, "_deliver", lapsing)
    with pytest.raises(lease.LostLock):
        scheduler.run_due(now=1)
    assert due.state == "fired"
    assert retired.id in scheduler.document()["entries"]


@pytest.mark.parametrize("stored", [None, {"token": "successor", "expires": 10**12}, {"token": "owner", "expires": 0}])
def test_lease_verification_rejects_absent_changed_or_expired_ownership(state, stored):
    from scripts.scheduler import lease

    if stored is not None:
        state.create("proof.lock", json.dumps({"lease": stored}).encode())
    with pytest.raises(RuntimeError, match="^scheduler lost its dispatch lock$"):
        lease.verify_lease(state, lease.Lease("proof.lock", "owner"))


def test_a_lease_is_written_with_sorted_keys(state, monkeypatch):
    from scripts.scheduler import lease

    monkeypatch.setattr(lease.uuid, "uuid4", lambda: Mock(hex="owner"))
    monkeypatch.setattr(lease.socket, "gethostname", lambda: "vm")
    state.create("proof.lock", b'{"z": 1}')
    lease.acquire(state, "proof.lock", now=100.0)
    written = b'{"lease": {"expires": 190.0, "machine": "vm", "seat": "", "token": "owner"}, "z": 1}'
    assert state.get("proof.lock").value == written


@pytest.mark.feature("scheduler-lease-names-its-holder")
def test_a_lease_names_the_machine_and_the_seat_that_hold_it_through_a_renewal(state: RedisStateStore) -> None:
    from scripts.scheduler import lease

    held = lease.acquire(state, "proof.lock", now=100.0, holder=lease.Holder("vm", "master@sw"))
    lease.renew(state, held, now=120.0)
    stored = kept(state)
    assert stored["lease"] == {"token": held.token, "expires": 210.0, "machine": "vm", "seat": "master@sw"}
    assert lease.held_by(stored, 209.0) == {"state": "held", "machine": "vm", "seat": "master@sw", "until": 210.0}
    assert lease.held_by(stored, 210.0)["state"] == "expired"


@pytest.mark.feature("scheduler-lease-names-its-holder")
def test_a_released_lease_leaves_its_last_holder_readable(
    monkeypatch: pytest.MonkeyPatch, state: RedisStateStore
) -> None:
    from scripts.scheduler import lease

    monkeypatch.setattr(lease, "time", SimpleNamespace(time=lambda: 130.0))
    assert lease.held_by({}, 100.0) == {"state": "none", "machine": "", "seat": ""}
    first = lease.acquire(state, "proof.lock", now=100.0, holder=lease.Holder("vm", "master@sw"))
    lease.release(state, first)
    stored = kept(state)
    assert "lease" not in stored
    assert lease.held_by(stored, 131.0) == {"state": "released", "machine": "vm", "seat": "master@sw", "at": 130.0}
    lease.acquire(state, "proof.lock", now=140.0, holder=lease.Holder("hive", "master@sw"))
    assert lease.held_by(kept(state), 141.0)["machine"] == "hive"


@pytest.mark.feature("scheduler-lease-names-its-holder")
def test_a_lease_written_before_holders_were_named_shows_no_machine(state: RedisStateStore) -> None:
    from scripts.scheduler import lease

    state.create("proof.lock", json.dumps({"lease": {"token": "old", "expires": 200.0}}).encode())
    stored = kept(state)
    assert lease.held_by(stored, 100.0) == {"state": "held", "machine": "", "seat": "", "until": 200.0}
    lease.release(state, lease.Lease("proof.lock", "old"))
    released = lease.held_by(kept(state), 100.0)
    assert (released["state"], released["machine"]) == ("released", "")


@pytest.mark.feature("scheduler-lease-names-its-holder")
def test_a_dispatch_names_the_scheduler_machine_and_its_seat(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from scripts.scheduler import lease
    from scripts.scheduler.core import Scheduler

    monkeypatch.setattr(lease, "Thread", Mock())
    store = RedisStateStore(fakeredis.FakeRedis(decode_responses=True), "scheduler")
    scheduler = Scheduler(store, machine="vm", seat="master@sw")
    scheduler.timer(owner="operator", payload="notice", delay=1, now=0).start(now=0)
    assert scheduler.run_due(now=1) == 1
    shown = lease.held_by(scheduler.document(), 1.0)
    assert (shown["state"], shown["machine"], shown["seat"]) == ("released", "vm", "master@sw")


def test_a_lease_is_lost_at_its_exact_expiry(state):
    from scripts.scheduler import lease

    held = lease.acquire(state, "proof.lock", now=100.0)
    with pytest.raises(RuntimeError, match="^scheduler lost its dispatch lock$"):
        lease.verify_lease(state, held, now=100.0 + lease.LEASE_SECONDS)


def test_a_release_by_a_former_holder_writes_nothing(state):
    from scripts.scheduler import lease

    lease.acquire(state, "proof.lock", now=100.0)
    before = state.get("proof.lock")
    lease.release(state, lease.Lease("proof.lock", "stranger"))
    assert state.get("proof.lock") == before


def test_a_conflicting_lease_write_retries_on_the_new_revision(state, monkeypatch):
    from scripts.events.bus import StateConflict
    from scripts.scheduler import lease

    create = state.create

    def racing(key, value):
        monkeypatch.setattr(state, "create", create)
        create(key, b'{"z": 1}')
        raise StateConflict("raced")

    monkeypatch.setattr(state, "create", racing)
    held = lease.acquire(state, "proof.lock", now=100.0)
    lease.verify_lease(state, held, now=101.0)
    assert json.loads(state.get("proof.lock").value)["z"] == 1


def test_a_lease_that_never_settles_is_refused(state, monkeypatch):
    from scripts.events.bus import StateConflict
    from scripts.scheduler import lease

    attempts = []

    def conflict(key, value):
        attempts.append(key)
        raise StateConflict("raced")

    monkeypatch.setattr(state, "create", conflict)
    with pytest.raises(StateConflict) as refused:
        lease.acquire(state, "proof.lock", now=100.0)
    assert str(refused.value) == "scheduler lease 'proof.lock' kept changing"
    assert attempts == ["proof.lock"] * lease.WRITE_TRIES


def test_a_held_wait_gives_up_at_its_exact_deadline(state, monkeypatch):
    from scripts.scheduler import lease

    lease.acquire(state, "proof.lock")
    monkeypatch.setattr(lease.time, "monotonic", lambda: 5.0)
    monkeypatch.setattr(lease.time, "sleep", lambda seconds: pytest.fail(f"slept {seconds}"))
    with pytest.raises(RuntimeError, match="^another scheduler"):
        with lease.held(state, "proof.lock", 0):
            pass
