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
    assert waiters(cluster) == {"later": {"started": start + 5, "renewed": start + 5}}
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
    if age <= module.LEASE_SECONDS:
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
    for elapsed in (5, 59, 60, 1200, 3600):
        before = len([method for method, _, _ in cluster.calls if method == "PUT"])
        clock[0] = start + elapsed
        cluster.lease["spec"]["renewTime"] = module.micro_time(clock[0])
        with pytest.raises(TimeoutError):
            module.acquire(cluster, "default", "shared", "waiting", timeout=0)
        after = len([method for method, _, _ in cluster.calls if method == "PUT"])
        if elapsed < 60:
            assert after == before
            renewed = start
        else:
            assert after == before + 1
            renewed = clock[0]
        assert waiters(cluster) == {"waiting": {"started": start, "renewed": renewed}}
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


@pytest.mark.feature("hive-rollout-wait-order")
@pytest.mark.parametrize("reason", ["window", "halted"])
def test_a_waiter_leaving_its_window_or_halting_drops_its_entry(monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "holder", timeout=0)
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "earlier", timeout=0)
    clock[0] += 5
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "later", timeout=0)
    assert set(waiters(cluster)) == {"earlier", "later"}
    if reason == "window":
        module.release(cluster, "default", "shared", "holder", "hive", "own")
        monkeypatch.setattr(module, "has_room", lambda window, now: window is None)
        hive = module.Hive(window=module.SyncWindow("0 */3 * * *", 600, "UTC", 2100))
        with pytest.raises(module.WindowClosed):
            module.acquire(cluster, "default", "shared", "earlier", timeout=0, hive=hive)
    else:
        clock[0] += module.LEASE_SECONDS
        queued(
            cluster,
            {
                "earlier": {"started": clock[0] - 100, "renewed": clock[0]},
                "later": {"started": clock[0] - 90, "renewed": clock[0]},
            },
        )
        with pytest.raises(module.Halted):
            module.acquire(cluster, "default", "shared", "earlier", timeout=0)
        module.clear(cluster, "default", "shared", "holder")
    assert set(waiters(cluster)) == {"later"}
    module.acquire(cluster, "default", "shared", "later", timeout=0, cool_off_seconds=0)
    assert cluster.lease["spec"]["holderIdentity"] == "later"


@pytest.mark.feature("hive-rollout-wait-order")
def test_waiters_with_the_same_start_have_a_stable_owner_order(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "previous", timeout=0)
    module.release(cluster, "default", "shared", "previous", "hive", "own")
    queued(
        cluster,
        {
            "zulu": {"started": clock[0], "renewed": clock[0]},
            "alpha": {"started": clock[0], "renewed": clock[0]},
        },
    )
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "zulu", timeout=0, cool_off_seconds=0)
    module.acquire(cluster, "default", "shared", "alpha", timeout=0, cool_off_seconds=0)
    assert cluster.lease["spec"]["holderIdentity"] == "alpha"
    assert set(waiters(cluster)) == {"zulu"}


@pytest.mark.feature("hive-rollout-wait-order")
@pytest.mark.parametrize("action", ["release", "abandon", "clear"])
def test_owner_write_conflicts_are_bounded(monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "holder", timeout=0)
    if action == "clear":
        clock[0] += module.LEASE_SECONDS + 1
    original = cluster.request
    conflicts = 0

    def conflict(method: str, path: str, body: Any = None) -> Any:
        nonlocal conflicts
        if method == "PUT":
            conflicts += 1
            raise module.Conflict()
        return original(method, path, body)

    monkeypatch.setattr(cluster, "request", conflict)
    with pytest.raises(module.Conflict):
        if action == "release":
            module.release(cluster, "default", "shared", "holder", "hive", "own")
        else:
            getattr(module, action)(cluster, "default", "shared", "holder")
    assert conflicts == 3
    assert cluster.lease["spec"]["holderIdentity"] == "holder"


@pytest.mark.feature("hive-rollout-wait-order")
@pytest.mark.parametrize("conflicts", [0, 1, 2, 3])
def test_conflict_retry_preserves_arguments_and_stops_at_the_write_limit(conflicts: int) -> None:
    module = rollout()
    calls: list[tuple[str, str]] = []

    def operation(value: str, *, owner: str) -> None:
        calls.append((value, owner))
        if len(calls) <= conflicts:
            raise module.Conflict()

    retry = module.retry_conflicts(operation)
    assert retry.__name__ == operation.__name__
    assert retry.__wrapped__ is operation
    if conflicts == 3:
        with pytest.raises(module.Conflict):
            retry("lease", owner="waiting")
    else:
        retry("lease", owner="waiting")
    assert calls == [("lease", "waiting")] * min(conflicts + 1, 3)


@pytest.mark.feature("hive-rollout-wait-order")
@pytest.mark.parametrize("outcome", ["healthy", "failed", "replaced", "missing"])
def test_release_keeps_waiter_renewals_and_checks_ownership_after_the_probe(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "holder", timeout=0)
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "waiting", timeout=0)
    started = clock[0]
    probes: list[float] = []
    original = cluster.request

    def request(method: str, path: str, body: Any = None) -> Any:
        if method == "PUT" and (
            cluster.lease is None or body["metadata"]["resourceVersion"] != cluster.lease["metadata"]["resourceVersion"]
        ):
            raise module.Conflict()
        return original(method, path, body)

    def probe(api: Any, namespace: str, deployments: list[Any], seconds: float) -> None:
        probes.append(seconds)
        clock[0] += seconds
        with pytest.raises(TimeoutError):
            module.acquire(cluster, "default", "shared", "waiting", timeout=0)
        if outcome == "failed":
            raise RuntimeError(module.PROBE_FAILED)
        if outcome == "replaced":
            cluster.lease["spec"]["holderIdentity"] = "replacement-owner"
        if outcome == "missing":
            cluster.lease = None

    monkeypatch.setattr(cluster, "request", request)
    monkeypatch.setattr(module, "start_probe", probe)
    if outcome == "healthy":
        module.release(cluster, "default", "shared", "holder", "hive", "own", start_probe_seconds=120)
        assert cluster.lease["spec"]["holderIdentity"] == ""
        assert cluster.lease["metadata"]["annotations"][module.HEALTHY_ANNOTATION] == str(clock[0])
    else:
        message = module.PROBE_FAILED if outcome == "failed" else "only the rollout owner"
        with pytest.raises(RuntimeError, match=message):
            module.release(cluster, "default", "shared", "holder", "hive", "own", start_probe_seconds=120)
        if outcome == "failed":
            assert cluster.lease["spec"]["holderIdentity"] == "holder"
            assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"
        elif outcome == "replaced":
            assert cluster.lease["spec"]["holderIdentity"] == "replacement-owner"
            assert module.HEALTHY_ANNOTATION not in cluster.lease["metadata"]["annotations"]
        else:
            assert cluster.lease is None
    assert probes == [120]
    if cluster.lease is not None:
        assert waiters(cluster) == {"waiting": {"started": started, "renewed": started + 120}}


@pytest.mark.feature("hive-rollout-wait-order")
@pytest.mark.parametrize("conflicts", [1, 3])
def test_release_preserves_the_first_probe_failure_when_its_marker_conflicts(
    monkeypatch: pytest.MonkeyPatch, conflicts: int
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "holder", timeout=0)
    failure = module.ProbeFailed(module.PROBE_FAILED)
    probes: list[float] = []
    marker_writes = 0
    original = cluster.request
    waiting = {"waiting": {"started": clock[0] - 10, "renewed": clock[0]}}

    def probe(api: Any, namespace: str, deployments: list[Any], seconds: float) -> None:
        probes.append(seconds)
        if len(probes) == 1:
            raise failure

    def request(method: str, path: str, body: Any = None) -> Any:
        nonlocal marker_writes
        marker = body is not None and body["metadata"].get("annotations", {}).get(module.RELEASE_FAILED_ANNOTATION)
        if method == "PUT" and marker == module.START_PROBE_FAILED_MARK:
            marker_writes += 1
            if marker_writes <= conflicts:
                queued(cluster, waiting)
                cluster.lease["metadata"]["resourceVersion"] = str(marker_writes)
                raise module.Conflict()
        return original(method, path, body)

    monkeypatch.setattr(cluster, "request", request)
    monkeypatch.setattr(module, "start_probe", probe)
    with pytest.raises(RuntimeError) as caught:
        module.release(cluster, "default", "shared", "holder", "hive", "own", start_probe_seconds=120)
    assert caught.value is failure
    assert probes == [120]
    assert marker_writes == min(conflicts + 1, module.WRITE_ATTEMPTS)
    assert cluster.lease["spec"]["holderIdentity"] == "holder"
    annotations = cluster.lease["metadata"]["annotations"]
    assert module.HEALTHY_ANNOTATION not in annotations
    assert annotations.get(module.RELEASE_FAILED_ANNOTATION) == (
        module.START_PROBE_FAILED_MARK if conflicts == 1 else module.CHECKING_MARK
    )
    assert waiters(cluster) == waiting


@pytest.mark.feature("hive-rollout-wait-order")
def test_release_keeps_the_checking_mark_when_the_success_write_exhausts_its_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "holder", timeout=0)
    writes = 0
    original = cluster.request

    def request(method: str, path: str, body: Any = None) -> Any:
        nonlocal writes
        if method == "PUT" and body["spec"].get("holderIdentity") == "":
            writes += 1
            raise module.Conflict()
        return original(method, path, body)

    monkeypatch.setattr(cluster, "request", request)
    monkeypatch.setattr(module, "start_probe", lambda *args: None)

    with pytest.raises(module.Conflict):
        module.release(cluster, "default", "shared", "holder", "hive", "own", start_probe_seconds=120)

    assert writes == module.WRITE_ATTEMPTS
    assert cluster.lease["spec"]["holderIdentity"] == "holder"
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == module.CHECKING_MARK
    assert module.HEALTHY_ANNOTATION not in cluster.lease["metadata"]["annotations"]


@pytest.mark.feature("hive-rollout-wait-order")
def test_a_release_on_a_lease_still_marked_checking_says_the_outcome_was_never_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "holder", timeout=0)
    cluster.lease["metadata"].setdefault("annotations", {})[module.RELEASE_FAILED_ANNOTATION] = module.CHECKING_MARK
    before = json.dumps(cluster.lease, sort_keys=True)
    calls = len(cluster.calls)
    monkeypatch.setattr(module, "start_probe", lambda *args: pytest.fail("a checking lease must not probe"))

    with pytest.raises(
        module.ProbeFailed, match="^the earlier release outcome was never recorded; rollout ownership retained$"
    ):
        module.release(cluster, "default", "shared", "holder", "hive", "own", start_probe_seconds=120)

    assert json.dumps(cluster.lease, sort_keys=True) == before
    assert [method for method, _, _ in cluster.calls[calls:]] == ["GET"]
