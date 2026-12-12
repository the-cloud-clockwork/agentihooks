import json
from typing import Any

import pytest

from tests.hive.test_rollout import Cluster, rollout, wall_clock

WAITERS = "agentihooks.io/rollout-waiters"


def waiters(cluster: Cluster) -> dict[str, dict[str, float]]:
    return json.loads(cluster.lease["metadata"].get("annotations", {}).get(WAITERS, "{}"))


def queued(cluster: Cluster, entries: dict[str, dict[str, float]]) -> None:
    cluster.lease["metadata"].setdefault("annotations", {})[WAITERS] = json.dumps(entries)


@pytest.mark.feature("hive-rollout-wait-order")
@pytest.mark.parametrize("cool_off", [0, 20])
def test_a_lone_waiter_preserves_acquisition_and_cooling(monkeypatch: pytest.MonkeyPatch, cool_off: int) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "hive", "own")
    start = clock[0]
    module.acquire(cluster, "default", "shared", "alone", cool_off_seconds=cool_off)
    assert clock[0] == start + cool_off
    assert cluster.lease["spec"]["holderIdentity"] == "alone"
    assert cluster.lease["spec"]["renewTime"] == module.micro_time(clock[0])
    assert cluster.lease["spec"]["leaseDurationSeconds"] == module.LEASE_SECONDS
    before = len(cluster.calls)
    module.acquire(cluster, "default", "shared", "alone", timeout=0)
    assert [method for method, _, _ in cluster.calls[before:]] == ["GET"]


@pytest.mark.feature("hive-rollout-wait-order")
def test_a_later_poll_cannot_overtake_the_earlier_waiter_at_cool_off_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    later_starts: list[float] = []

    def later_polls(now: float) -> None:
        with pytest.raises(TimeoutError):
            module.acquire(cluster, "default", "shared", "later", timeout=0, cool_off_seconds=20)
        rows = waiters(cluster)
        assert rows["earlier"]["started"] == start
        assert rows["later"]["started"] == start + 5
        later_starts.append(rows["later"]["started"])

    clock = wall_clock(monkeypatch, module, later_polls)
    module.acquire(cluster, "default", "shared", "previous", timeout=0)
    module.release(cluster, "default", "shared", "previous", "hive", "own")
    start = clock[0]
    module.acquire(cluster, "default", "shared", "earlier", cool_off_seconds=20)
    assert clock[0] == start + 20
    assert cluster.lease["spec"]["holderIdentity"] == "earlier"
    assert waiters(cluster) == {"later": {"started": start + 5, "renewed": start + 20}}
    assert later_starts == [start + 5] * 4
    module.release(cluster, "default", "shared", "earlier", "hive", "own")
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "earlier", timeout=0, cool_off_seconds=0)
    module.acquire(cluster, "default", "shared", "later", timeout=0, cool_off_seconds=0)
    assert cluster.lease["spec"]["holderIdentity"] == "later"
    assert "later" not in waiters(cluster)


@pytest.mark.feature("hive-rollout-wait-order")
@pytest.mark.parametrize("age", [3599, 3600, 3601])
def test_waiter_liveness_expires_at_its_lease_limit(monkeypatch: pytest.MonkeyPatch, age: int) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: pytest.fail("a zero timeout must not sleep"))
    module.acquire(cluster, "default", "shared", "previous", timeout=0)
    module.release(cluster, "default", "shared", "previous", "hive", "own")
    queued(cluster, {"departed": {"started": clock[0] - 7200, "renewed": clock[0] - age}})
    if age < module.LEASE_SECONDS:
        with pytest.raises(TimeoutError):
            module.acquire(cluster, "default", "shared", "live", timeout=0, cool_off_seconds=0)
        assert "departed" in waiters(cluster)
    else:
        module.acquire(cluster, "default", "shared", "live", timeout=0, cool_off_seconds=0)
        assert cluster.lease["spec"]["holderIdentity"] == "live"
        assert "departed" not in waiters(cluster)


@pytest.mark.feature("hive-rollout-wait-order")
def test_a_waiter_refreshes_its_liveness_without_restarting_its_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "holder", timeout=0)
    start = clock[0]
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "waiting", timeout=0)
    assert waiters(cluster) == {"waiting": {"started": start, "renewed": start}}
    for advance in (1200, 2400):
        clock[0] += advance
        cluster.lease["spec"]["renewTime"] = module.micro_time(clock[0])
        with pytest.raises(TimeoutError):
            module.acquire(cluster, "default", "shared", "waiting", timeout=0)
        assert waiters(cluster) == {"waiting": {"started": start, "renewed": clock[0]}}
    module.release(cluster, "default", "shared", "holder", "hive", "own")
    module.acquire(cluster, "default", "shared", "waiting", timeout=0, cool_off_seconds=0)
    assert cluster.lease["spec"]["holderIdentity"] == "waiting"
    assert waiters(cluster) == {}


@pytest.mark.feature("hive-rollout-wait-order")
def test_registration_conflict_rereads_and_keeps_the_waiter_that_registered_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "previous", timeout=0)
    module.release(cluster, "default", "shared", "previous", "hive", "own")
    original = cluster.request
    raced = False

    def race(method: str, path: str, body: Any = None) -> Any:
        nonlocal raced
        if method == "PUT" and not raced:
            raced = True
            queued(cluster, {"earlier": {"started": clock[0] - 1, "renewed": clock[0]}})
            cluster.lease["metadata"]["resourceVersion"] = "raced"
            raise module.Conflict()
        return original(method, path, body)

    monkeypatch.setattr(cluster, "request", race)
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "later", timeout=10, cool_off_seconds=0)
    assert raced
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert set(waiters(cluster)) == {"earlier", "later"}


@pytest.mark.feature("hive-rollout-wait-order")
@pytest.mark.parametrize("action", ["release", "failed_release", "abandon", "clear"])
def test_owner_writes_retry_conflicts_without_losing_new_waiters(monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "holder", timeout=0)
    if action == "clear":
        clock[0] += module.LEASE_SECONDS + 1
    cluster.healthy = action != "failed_release"
    original = cluster.request
    raced = False

    def race(method: str, path: str, body: Any = None) -> Any:
        nonlocal raced
        if method == "PUT" and not raced:
            raced = True
            queued(cluster, {"waiting": {"started": clock[0] - 10, "renewed": clock[0]}})
            cluster.lease["metadata"]["resourceVersion"] = "raced"
            raise module.Conflict()
        return original(method, path, body)

    monkeypatch.setattr(cluster, "request", race)
    if action == "failed_release":
        with pytest.raises(RuntimeError, match="not serving"):
            module.release(cluster, "default", "shared", "holder", "hive", "own")
        module.abandon(cluster, "default", "shared", "holder")
        assert cluster.lease["spec"]["holderIdentity"] == "holder"
        assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"
    elif action == "release":
        module.release(cluster, "default", "shared", "holder", "hive", "own")
        assert cluster.lease["metadata"]["annotations"][module.HEALTHY_ANNOTATION] == str(clock[0])
    else:
        getattr(module, action)(cluster, "default", "shared", "holder")
    assert raced
    assert waiters(cluster) == {"waiting": {"started": clock[0] - 10, "renewed": clock[0]}}
    if action != "failed_release":
        assert cluster.lease["spec"]["holderIdentity"] == ""
