"""The master launch lock of a swarm: one Redis set if absent key with a lease, taken by every master starter before
it launches, released when its launch ends and never released by a holder that lost it."""

import time
from typing import Any

import pytest

from scripts.swarm import master_launch, master_lock
from scripts.swarm.store import SwarmError
from scripts.tick.steps import masters
from tests.swarm.test_cli import env  # noqa: F401
from tests.swarm.test_master_launch import ResumingRuntime, gone_master, stored_master_login, up  # noqa: F401

pytestmark = pytest.mark.unit

NOW = 1_791_380_000_000
LEASE_MS = 5 * 60 * 1000


@pytest.fixture
def swarm(up: tuple[Any, Any, ResumingRuntime]) -> tuple[Any, ResumingRuntime]:  # noqa: F811
    """The created swarm sw with no master, and its runtime."""
    store, _, rt = up
    return store, rt


def held_by(store: Any) -> str | None:
    """The raw value of swarm sw's master launch lock, None when nobody holds it."""
    return store.redis.get(store.key("sw", "master-launch-lock"))


@pytest.mark.feature("master-launch-lock")
def test_the_lock_is_the_swarm_key_set_if_absent_with_its_lease_and_holder(swarm: tuple[Any, ResumingRuntime]) -> None:
    store, _ = swarm
    assert master_lock.key(store, "sw") == store.key("sw", "master-launch-lock")
    with master_lock.held(store, "sw", "tick master") as refused:
        assert refused == ""
        assert str(held_by(store)).startswith("tick master ")
        assert LEASE_MS - 1000 < store.redis.pttl(master_lock.key(store, "sw")) <= LEASE_MS
        with master_lock.held(store, "sw", "master up") as second:
            assert second == "the master launch lock of swarm sw is held by tick master, so no second master starts"
        assert str(held_by(store)).startswith("tick master ")
    assert held_by(store) is None


@pytest.mark.feature("master-fallback-reboot-hardening")
def test_a_held_lock_renews_its_lease_while_its_launch_runs(
    swarm: tuple[Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _ = swarm
    monkeypatch.setattr(master_lock, "RENEW_S", 0.01, raising=False)
    with master_lock.held(store, "sw", "master up"):
        store.redis.pexpire(master_lock.key(store, "sw"), 1000)
        assert renewed(store, LEASE_MS - 1000, 2.0)


@pytest.mark.feature("master-fallback-reboot-hardening")
def test_a_lock_that_changed_hands_is_never_renewed_by_its_old_holder(
    swarm: tuple[Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _ = swarm
    monkeypatch.setattr(master_lock, "RENEW_S", 0.01, raising=False)
    with master_lock.held(store, "sw", "tick master"):
        store.redis.set(master_lock.key(store, "sw"), "master up 1", px=1000)
        assert not renewed(store, 1000, 0.2)
    assert held_by(store) == "master up 1"


@pytest.mark.feature("master-fallback-reboot-hardening")
def test_a_redis_error_in_one_renewal_leaves_the_next_renewal_to_run(
    swarm: tuple[Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import StoreSilent as RedisTimeout

    store, _ = swarm
    renew, failed = master_lock._renew, []

    def flaky(held: Any, name: str, token: str) -> bool:
        if not failed:
            failed.append(name)
            raise RedisTimeout("Timeout reading from socket")
        return renew(held, name, token)

    monkeypatch.setattr(master_lock, "RENEW_S", 0.01)
    monkeypatch.setattr(master_lock, "_renew", flaky)
    with master_lock.held(store, "sw", "master up"):
        store.redis.pexpire(master_lock.key(store, "sw"), 1000)
        assert renewed(store, LEASE_MS - 1000, 2.0)
    assert failed == [master_lock.key(store, "sw")]


@pytest.mark.feature("master-fallback-reboot-hardening")
def test_a_release_that_fails_leaves_no_renewal_running(
    swarm: tuple[Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import StoreSilent as RedisTimeout

    store, _ = swarm

    def release(held: Any, name: str, token: str) -> None:
        raise RedisTimeout("Timeout reading from socket")

    monkeypatch.setattr(master_lock, "RENEW_S", 0.01)
    monkeypatch.setattr(master_lock, "_release", release)
    with pytest.raises(RedisTimeout), master_lock.held(store, "sw", "tick master"):
        pass
    store.redis.pexpire(master_lock.key(store, "sw"), 1000)
    assert not renewed(store, 1000, 0.2)


@pytest.mark.feature("master-fallback-reboot-hardening")
def test_the_lock_renews_its_five_minute_lease_every_minute() -> None:
    assert (master_lock.RENEW_S, master_lock.LEASE_MS) == (60, LEASE_MS)


class Conflicted:
    """A store whose lock key changes between the renewal's watch and its write."""

    def __init__(self) -> None:
        self.redis = self

    def pipeline(self) -> "Conflicted":
        return self

    def __enter__(self) -> "Conflicted":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def watch(self, name: str) -> None:
        return None

    def get(self, name: str) -> str:
        return "master up 1"

    def multi(self) -> None:
        return None

    def pexpire(self, name: str, ms: int) -> None:
        return None

    def execute(self) -> None:
        from scripts.storage.errors import Changed

        raise Changed("the lock changed during the renewal")


@pytest.mark.feature("master-fallback-reboot-hardening")
def test_a_renewal_whose_lock_changes_during_its_write_stops_renewing() -> None:
    assert master_lock._renew(Conflicted(), "lock", "master up 1") is False


def renewed(store: Any, above: int, within: float) -> bool:
    """Whether swarm sw's master launch lock lease climbs above ``above`` milliseconds within ``within`` seconds."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if store.redis.pttl(master_lock.key(store, "sw")) > above:
            return True
        time.sleep(0.01)
    return False


@pytest.mark.feature("master-launch-lock")
def test_the_lock_is_released_when_its_launch_raises(swarm: tuple[Any, ResumingRuntime]) -> None:
    store, _ = swarm
    with pytest.raises(RuntimeError), master_lock.held(store, "sw", "tick master"):
        raise RuntimeError("launch failed")
    assert held_by(store) is None


@pytest.mark.feature("master-launch-lock")
def test_a_lock_that_changed_hands_is_never_released_by_its_old_holder(swarm: tuple[Any, ResumingRuntime]) -> None:
    store, _ = swarm
    with master_lock.held(store, "sw", "tick master"):
        store.redis.set(master_lock.key(store, "sw"), "master up 1")
    assert held_by(store) == "master up 1"


@pytest.mark.feature("master-launch-lock")
def test_a_lock_taken_over_during_its_release_is_left_to_its_new_holder(
    swarm: tuple[Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _ = swarm
    pipeline = store.redis.pipeline

    def racing() -> Any:
        """A pipeline whose transaction starts only after another starter took the lock over."""
        pipe = pipeline()
        multi = pipe.multi

        def taken() -> None:
            """Take the lock over, then start the transaction."""
            store.redis.set(master_lock.key(store, "sw"), "master up 2")
            multi()

        monkeypatch.setattr(pipe, "multi", taken)
        return pipe

    with master_lock.held(store, "sw", "tick master"):
        monkeypatch.setattr(store.redis, "pipeline", racing)
    assert held_by(store) == "master up 2"


@pytest.mark.feature("master-launch-lock")
def test_a_refusal_whose_holder_just_expired_says_so(
    swarm: tuple[Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _ = swarm
    monkeypatch.setattr(store.redis, "set", lambda *args, **kwargs: None)
    with master_lock.held(store, "sw", "master up") as refused:
        assert refused == (
            "the master launch lock of swarm sw is held by a starter whose lease just ended, so no second master starts"
        )


@pytest.mark.feature("master-launch-lock")
def test_a_held_lock_refuses_the_tick_master_step(swarm: tuple[Any, ResumingRuntime]) -> None:
    store, rt = swarm
    with master_lock.held(store, "sw", "master up"):
        said = masters._master("sw", store.config("sw"), store, rt, NOW)
    assert said == ["the master launch lock of swarm sw is held by master up, so no second master starts"]
    assert rt.masters == []
    assert store.agents("sw") == []


@pytest.mark.feature("master-launch-lock")
@pytest.mark.parametrize("choice", [master_launch.NEW, master_launch.REPLACE])
def test_a_held_lock_refuses_master_up(swarm: tuple[Any, ResumingRuntime], choice: str) -> None:
    store, rt = swarm
    with master_lock.held(store, "sw", "tick master"), pytest.raises(SwarmError) as refused:
        master_launch.up(store, "sw", rt, NOW, choice, input, print)
    assert str(refused.value) == "the master launch lock of swarm sw is held by tick master, so no second master starts"
    assert rt.masters == []
    assert store.agents("sw") == []


@pytest.mark.feature("woken-slave-revive-lock")
def test_a_held_lock_refuses_the_last_master_brought_back_by_hand(swarm: tuple[Any, ResumingRuntime]) -> None:
    store, rt = swarm
    gone_master(store)
    with master_lock.held(store, "sw", "tick master"), pytest.raises(SwarmError) as refused:
        master_launch.up(store, "sw", rt, NOW, master_launch.LAST, input, print)
    assert str(refused.value) == "the master launch lock of swarm sw is held by tick master, so no second master starts"
    assert rt.resumed == [] and rt.masters == []
    assert store.agents("sw") == []


@pytest.mark.feature("woken-slave-revive-lock")
@pytest.mark.parametrize("failure", ["", "herdr never answered"])
def test_the_last_master_brought_back_by_hand_releases_the_lock(
    swarm: tuple[Any, ResumingRuntime], failure: str
) -> None:
    store, rt = swarm
    gone_master(store)
    rt.resume_fail = failure
    launched = master_launch.up(store, "sw", rt, NOW, "", lambda question: "1" if "Choose" in question else "y", print)
    assert launched.choice == (master_launch.NEW if failure else master_launch.LAST)
    assert held_by(store) is None


@pytest.mark.feature("master-launch-lock")
def test_the_tick_master_step_and_master_up_release_the_lock_after_their_launch(
    swarm: tuple[Any, ResumingRuntime],
) -> None:
    store, rt = swarm
    masters._master("sw", store.config("sw"), store, rt, NOW)
    assert held_by(store) is None
    rt.fail = True
    with pytest.raises(SwarmError):
        master_launch.up(store, "sw", rt, NOW, master_launch.REPLACE, input, print)
    assert held_by(store) is None
