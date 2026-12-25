import copy
import importlib
from collections.abc import Callable
from types import ModuleType
from typing import Any

import pytest


def replica_set(uid: str, revision: str) -> dict[str, Any]:
    return {
        "metadata": {
            "name": f"worker-{uid}",
            "uid": uid,
            "ownerReferences": [{"uid": "deployment"}],
            "annotations": {"deployment.kubernetes.io/revision": revision},
        }
    }


def pod(
    name: str,
    owner: str = "current",
    phase: str = "Running",
    ready: str = "True",
    containers: tuple[bool, ...] = (True,),
    restarts: int = 0,
    deleting: bool = False,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {"name": name, "ownerReferences": [{"uid": owner}]}
    if deleting:
        metadata["deletionTimestamp"] = "2026-12-12T00:00:00Z"
    return {
        "metadata": metadata,
        "status": {
            "phase": phase,
            "conditions": [{"type": "Ready", "status": ready}],
            "containerStatuses": [
                {"name": f"c{index}", "ready": state, "restartCount": restarts}
                for index, state in enumerate(containers)
            ],
        },
    }


class Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = 0.0
        self.start = start
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.start + self.now

    def sleep(self, seconds: float) -> None:
        assert seconds > 0
        assert len(self.sleeps) < 1000
        self.sleeps.append(seconds)
        self.now += seconds


def clocked(monkeypatch: pytest.MonkeyPatch, module: ModuleType) -> Clock:
    clock = Clock()
    monkeypatch.setattr(module.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(module.time, "time", clock.time)
    monkeypatch.setattr(module.time, "sleep", clock.sleep)
    return clock


class Cluster:
    def __init__(self) -> None:
        self.lease: Any = None
        self.calls = []
        self.healthy = True
        self.events: list[Any] = []
        self.replica_sets: list[Any] = [replica_set("current", "2"), replica_set("old", "1")]
        self.pod_reads: list[list[Any]] = [[pod("worker-a")]]

    def request(self, method: str, path: str, body: Any = None) -> Any:
        import re

        assert method in ("GET", "POST", "PUT")
        self.calls.append((method, path, copy.deepcopy(body)))
        if "deployments" in path:
            assert method == "GET"
            assert re.fullmatch(r"/apis/apps/v1/namespaces/[^/]+/deployments/[^/]+", path)
            return {
                "metadata": {
                    "name": "hive-worker-hive",
                    "namespace": "hive",
                    "generation": 2,
                    "uid": "deployment",
                    "annotations": {"deployment.kubernetes.io/revision": "2"},
                },
                "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "worker"}}},
                "status": {
                    "observedGeneration": 2,
                    "updatedReplicas": 1,
                    "readyReplicas": int(self.healthy),
                    "availableReplicas": int(self.healthy),
                },
            }
        if "events" in path:
            assert method == "POST"
            assert re.fullmatch(r"/api/v1/namespaces/[^/]+/events", path)
            self.events.append(copy.deepcopy(body))
            return copy.deepcopy(body)
        if path == "/apis/apps/v1/namespaces/hive/replicasets?labelSelector=app%3Dworker":
            assert method == "GET"
            return {"items": copy.deepcopy(self.replica_sets)}
        if path == "/api/v1/namespaces/hive/pods?labelSelector=app%3Dworker":
            assert method == "GET"
            read = self.pod_reads[0] if len(self.pod_reads) == 1 else self.pod_reads.pop(0)
            return {"items": copy.deepcopy(read)}
        route = re.fullmatch(r"/apis/coordination.k8s.io/v1/namespaces/([^/]+)/leases(?:/([^/]+))?", path)
        assert route is not None
        if method == "GET":
            assert route[2]
            return copy.deepcopy(self.lease)
        assert body["apiVersion"] == "coordination.k8s.io/v1"
        assert body["kind"] == "Lease"
        assert body["metadata"]["namespace"] == route[1]
        if method == "POST":
            assert route[2] is None
            assert body["metadata"]["name"]
            if self.lease is not None:
                raise importlib.import_module("scripts.hive.rollout").Conflict()
        else:
            assert body["metadata"]["name"] == route[2]
            assert body["metadata"]["resourceVersion"] == self.lease["metadata"]["resourceVersion"]
        self.lease = copy.deepcopy(body)
        self.lease["metadata"]["resourceVersion"] = str(len(self.calls))
        return copy.deepcopy(self.lease)


def rollout():
    return importlib.import_module("scripts.hive.rollout")


def test_a_waiting_release_cannot_take_ownership_or_mutate_a_hive():
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "second", timeout=0)
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert not any(
        method == "DELETE" or ("deployments" in path and method != "GET") for method, path, _ in cluster.calls
    )


def test_a_failed_replacement_holds_the_lock_with_an_expiry() -> None:
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    cluster.healthy = False
    with pytest.raises(RuntimeError, match="^replacement hive is not serving; rollout ownership retained$"):
        module.release(cluster, "default", "shared", "first", "hive", "hive-worker-hive")
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert cluster.lease["spec"]["leaseDurationSeconds"] == module.LEASE_SECONDS


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_a_failed_release_marks_the_lease_so_syncfail_abandon_keeps_it_held() -> None:
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    cluster.healthy = False
    with pytest.raises(RuntimeError, match="^replacement hive is not serving; rollout ownership retained$"):
        module.release(cluster, "default", "shared", "first", "hive", "own")
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"
    module.abandon(cluster, "default", "shared", "first")
    assert cluster.lease["spec"]["holderIdentity"] == "first"


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_a_broken_serving_read_marks_the_lease_too_instead_of_leaving_it_unmarked() -> None:
    module = rollout()
    cluster = Cluster()
    original = cluster.request

    def broken(method: str, path: str, body: Any = None) -> Any:
        if "deployments" in path:
            raise RuntimeError("Kubernetes refused rollout request: 500")
        return original(method, path, body)

    module.acquire(cluster, "default", "shared", "first", timeout=0)
    cluster.request = broken
    with pytest.raises(RuntimeError, match="^Kubernetes refused rollout request: 500$"):
        module.release(cluster, "default", "shared", "first", "hive", "own")
    cluster.request = original
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"
    module.abandon(cluster, "default", "shared", "first")
    assert cluster.lease["spec"]["holderIdentity"] == "first"


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_abandon_on_a_preroll_sync_failure_frees_the_lease_and_clears_a_stale_healthy_at() -> None:
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "hive", "own")
    assert module.HEALTHY_ANNOTATION in cluster.lease["metadata"]["annotations"]
    module.acquire(cluster, "default", "shared", "first", timeout=0, cool_off_seconds=0)
    module.abandon(cluster, "default", "shared", "first")
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert module.HEALTHY_ANNOTATION not in cluster.lease["metadata"]["annotations"]


@pytest.mark.feature("hives-follow-one-dev-chart")
@pytest.mark.parametrize(
    ("served_before", "serves_after", "holder"),
    [(True, False, "first"), (True, True, ""), (False, False, "")],
)
def test_a_failed_sync_keeps_the_lease_only_when_the_hive_it_found_serving_is_lost(
    served_before: bool, serves_after: bool, holder: str
) -> None:
    module = rollout()
    cluster = Cluster()
    if not served_before:
        cluster.pod_reads = [[pod("worker-a", ready="False")]]
    hive = module.Hive("hive", None, "hive-worker-hive")
    module.acquire(cluster, "default", "shared", "first", timeout=0, hive=hive)
    cluster.healthy = serves_after
    module.abandon(cluster, "default", "shared", "first", hive)
    assert cluster.lease["spec"]["holderIdentity"] == holder
    if holder:
        with pytest.raises(TimeoutError):
            module.acquire(cluster, "default", "shared", "second", timeout=0, cool_off_seconds=0)
        cluster.healthy = True
        module.release(cluster, "default", "shared", "first", "hive", "hive-worker-hive")
        assert cluster.lease["spec"]["holderIdentity"] == ""


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_clear_frees_a_lease_and_drops_the_release_failed_marker() -> None:
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    cluster.healthy = False
    with pytest.raises(RuntimeError):
        module.release(cluster, "default", "shared", "first", "hive", "own")
    module.clear(cluster, "default", "shared", "first")
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert module.RELEASE_FAILED_ANNOTATION not in cluster.lease["metadata"]["annotations"]


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_clear_refuses_a_healthy_lease_or_the_wrong_owner() -> None:
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(RuntimeError, match="^lease is not a stuck owner's; refusing to clear$"):
        module.clear(cluster, "default", "shared", "first")
    cluster.healthy = False
    with pytest.raises(RuntimeError):
        module.release(cluster, "default", "shared", "first", "hive", "own")
    with pytest.raises(RuntimeError, match="^lease is not a stuck owner's; refusing to clear$"):
        module.clear(cluster, "default", "shared", "second")
    assert cluster.lease["spec"]["holderIdentity"] == "first"


def test_clear_without_a_lease_changes_nothing() -> None:
    module = rollout()
    cluster = Cluster()
    module.clear(cluster, "default", "shared", "first")
    assert cluster.lease is None
    assert [call[0] for call in cluster.calls] == ["GET"]


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_the_live_incident_lease_recovers_its_own_owner_and_halts_every_other_hive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    cluster.lease = {
        "apiVersion": "coordination.k8s.io/v1",
        "kind": "Lease",
        "metadata": {"name": "agentihooks-hive-rollout", "namespace": "default", "resourceVersion": "1"},
        "spec": {
            "holderIdentity": "swarm-hive-001/swarm-hive-001",
            "leaseDurationSeconds": module.LEASE_SECONDS,
            "renewTime": module.micro_time(0.0),
        },
    }
    monkeypatch.setattr(module.time, "time", lambda: 10_000.0)
    module.acquire(cluster, "default", "agentihooks-hive-rollout", "swarm-hive-001/swarm-hive-001", timeout=0)
    assert cluster.lease["spec"]["holderIdentity"] == "swarm-hive-001/swarm-hive-001"
    with pytest.raises(module.Halted):
        module.acquire(
            cluster,
            "default",
            "agentihooks-hive-rollout",
            "swarm-hive-003/swarm-hive-003",
            timeout=0,
            hive=module.Hive("swarm-hive-003"),
        )
    assert len(cluster.events) == 1
    module.clear(cluster, "default", "agentihooks-hive-rollout", "swarm-hive-001/swarm-hive-001")
    assert cluster.lease["spec"]["holderIdentity"] == ""
    module.acquire(cluster, "default", "agentihooks-hive-rollout", "swarm-hive-003/swarm-hive-003", timeout=0)
    assert cluster.lease["spec"]["holderIdentity"] == "swarm-hive-003/swarm-hive-003"


def wall_clock(monkeypatch: pytest.MonkeyPatch, module: ModuleType, step: Callable[[float], None]) -> list[float]:
    clock = [1_000_000.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds
        step(clock[0])

    monkeypatch.setattr(module.time, "time", lambda: clock[0])
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module.time, "sleep", sleep)
    return clock


@pytest.mark.feature("hive-rollout-lease-failed-sync")
def test_a_failed_sync_frees_the_lease_for_the_next_hive(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    cluster.healthy = False
    failed = []

    def sync_fails(now: float) -> None:
        if not failed:
            failed.append(now)
            module.abandon(cluster, "default", "shared", "second")
            assert cluster.lease["spec"]["holderIdentity"] == "first"
            module.abandon(cluster, "default", "shared", "first")
            assert cluster.lease["spec"]["holderIdentity"] == ""

    clock = wall_clock(monkeypatch, module, sync_fails)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.acquire(cluster, "default", "shared", "second")
    assert failed == [clock[0]]
    assert cluster.lease["spec"]["holderIdentity"] == "second"


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_a_lease_left_by_a_dead_sync_halts_the_rollout_for_the_waiting_hive(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    seen = []

    def sync_died(now: float) -> None:
        seen.append(cluster.lease["spec"]["holderIdentity"])

    clock = wall_clock(monkeypatch, module, sync_died)
    start = clock[0]
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(module.Halted) as failed:
        module.acquire(cluster, "default", "shared", "second", hive=module.Hive("hive"))
    assert str(failed.value) == (
        f"hive rollout lease is still held by first past its {module.LEASE_SECONDS}s lease limit with no "
        "confirmed healthy release; halting the rollout for every later hive"
    )
    assert set(seen) == {"first"}
    assert module.LEASE_SECONDS < clock[0] - start <= module.LEASE_SECONDS + 5
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert len(cluster.events) == 1
    assert cluster.events[0]["reason"] == "HiveRolloutHalted"
    assert cluster.events[0]["metadata"]["namespace"] == "hive"
    assert cluster.events[0]["message"] == str(failed.value)
    assert cluster.events[0]["source"]["component"] == "second"


def test_halted_without_a_hive_namespace_raises_no_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(module.Halted):
        module.acquire(cluster, "default", "shared", "second")
    assert cluster.events == []
    assert clock[0] > 0


def test_a_failed_alert_post_never_masks_the_halted_rollout(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    original = cluster.request

    def broken(method: str, path: str, body: Any = None) -> Any:
        if "events" in path:
            raise RuntimeError("Kubernetes refused rollout request: 403")
        return original(method, path, body)

    cluster.request = broken
    wall_clock(monkeypatch, module, lambda now: None)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(module.Halted, match="first"):
        module.acquire(cluster, "default", "shared", "second", hive=module.Hive("hive"))


def test_alert_raises_the_exact_warning_event_the_master_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    monkeypatch.setattr(module.time, "time", lambda: 200.0)
    module.alert(cluster, "team/one", "swarm-hive-001/swarm-hive-001", "halted: lease stuck")
    assert len(cluster.events) == 1
    assert cluster.calls[-1][1] == "/api/v1/namespaces/team%2Fone/events"
    stamp = module.micro_time(200.0)
    assert cluster.events[0] == {
        "apiVersion": "v1",
        "kind": "Event",
        "metadata": {"generateName": "hive-rollout-halted-", "namespace": "team/one"},
        "involvedObject": {"apiVersion": "v1", "kind": "Namespace", "name": "team/one"},
        "reason": "HiveRolloutHalted",
        "message": "halted: lease stuck",
        "type": "Warning",
        "source": {"component": "swarm-hive-001/swarm-hive-001"},
        "firstTimestamp": stamp,
        "lastTimestamp": stamp,
        "count": 1,
    }


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_a_healthy_release_still_holds_the_next_hive_for_its_cool_off(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    waited: list[float] = []
    clock = wall_clock(monkeypatch, module, lambda now: waited.append(now))
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "hive", "own")
    assert cluster.lease["spec"]["holderIdentity"] == ""
    start = clock[0]
    module.acquire(cluster, "default", "shared", "second", cool_off_seconds=20)
    assert cluster.lease["spec"]["holderIdentity"] == "second"
    assert all(moment - start < 20 for moment in waited[:-1])
    assert clock[0] - start >= 20


@pytest.mark.feature("hive-rollout-staggered-cooloff")
@pytest.mark.parametrize("clock", [0.0, 1.0, 1800.0, 1_700_000_000.0])
def test_a_lease_that_never_existed_skips_the_cool_off_at_any_clock_value(
    monkeypatch: pytest.MonkeyPatch, clock: float
) -> None:
    module = rollout()
    cluster = Cluster()
    monkeypatch.setattr(module.time, "time", lambda: clock)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    assert cluster.lease["spec"]["holderIdentity"] == "first"


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_release_records_when_the_hive_was_confirmed_healthy(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    monkeypatch.setattr(module.time, "time", lambda: 123.0)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "hive", "own")
    assert cluster.lease["metadata"]["annotations"][module.HEALTHY_ANNOTATION] == "123.0"
    assert module.healthy_at(cluster.lease) == 123.0
    assert module.healthy_at(None) is None


def test_a_lease_without_a_renew_time_or_duration_never_expires() -> None:
    module = rollout()
    renewed = module.micro_time(100.0)
    assert not module.expired({"leaseDurationSeconds": 10}, 1e9)
    assert not module.expired({"renewTime": renewed}, 1e9)
    assert not module.expired({"renewTime": renewed, "leaseDurationSeconds": 10}, 110.0)
    assert module.expired({"renewTime": renewed, "leaseDurationSeconds": 10}, 110.5)


def test_lease_times_are_utc_in_any_local_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    module = rollout()
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        assert module.micro_time(0.0) == "1970-01-01T00:00:00.000000Z"
        renewed = {"renewTime": "1970-01-01T00:00:00.000000Z", "leaseDurationSeconds": 10}
        assert not module.expired(renewed, 10.0)
        assert module.expired(renewed, 10.5)
    finally:
        monkeypatch.undo()
        time.tzset()


def test_abandon_without_a_lease_changes_nothing() -> None:
    module = rollout()
    cluster = Cluster()
    module.abandon(cluster, "default", "shared", "first")
    assert cluster.lease is None
    assert [call[0] for call in cluster.calls] == ["GET"]


def test_only_the_owner_can_release_after_the_current_generation_serves():
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(RuntimeError, match="^only the rollout owner can release the lease$"):
        module.release(cluster, "default", "shared", "second", "hive", "hive-worker-hive")
    module.release(cluster, "default", "shared", "first", "hive", "hive-worker-hive")
    module.acquire(cluster, "default", "shared", "second", timeout=0, cool_off_seconds=0)
    assert cluster.lease["spec"]["holderIdentity"] == "second"


def test_serving_rejects_old_generations_and_old_replicas():
    module = rollout()
    deployment = Cluster().request("GET", "/apis/apps/v1/namespaces/hive/deployments/own")
    assert module.serving(deployment)
    for key, value in [
        ("observedGeneration", 1),
        ("updatedReplicas", 0),
        ("availableReplicas", 0),
        ("readyReplicas", 0),
    ]:
        stale = copy.deepcopy(deployment)
        stale["status"][key] = value
        assert not module.serving(stale)


def test_acquisition_conflict_reads_the_winner_instead_of_overwriting_it():
    module = rollout()
    cluster = Cluster()
    original = cluster.request

    def race(method, path, body=None):
        if method == "POST":
            winner = copy.deepcopy(body)
            winner["spec"]["holderIdentity"] = "winner"
            original(method, path, winner)
            raise module.Conflict()
        return original(method, path, body)

    cluster.request = race
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "loser", timeout=0)
    assert cluster.lease["spec"]["holderIdentity"] == "winner"


def test_readiness_needs_a_recent_successful_heartbeat(tmp_path):
    module = rollout()
    marker = tmp_path / "ready"
    assert not module.ready(marker, now=100)
    marker.touch()
    import os

    os.utime(marker, (100, 100))
    assert module.ready(marker, now=100)
    assert module.ready(marker, now=110)
    assert not module.ready(marker, now=160)
    assert not module.ready(marker, now=99)


def test_a_release_checks_every_worker_before_releasing_ownership():
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    original = cluster.request

    def unhealthy_second(method, path, body=None):
        result = original(method, path, body)
        if path.endswith("/second"):
            result["status"]["readyReplicas"] = 0
        return result

    cluster.request = unhealthy_second
    with pytest.raises(RuntimeError, match="^replacement hive is not serving; rollout ownership retained$"):
        module.release(cluster, "default", "shared", "first", "hive", "first,second")
    assert cluster.lease["spec"]["holderIdentity"] == "first"


@pytest.mark.parametrize("status", [200, 201, 404, 409, 500])
def test_kubernetes_transport_preserves_api_failures(monkeypatch, status):
    from types import SimpleNamespace

    from scripts.swarm_v2.kubernetes.client import KubeHttp

    module = rollout()
    calls = []
    body = {"spec": {"holderIdentity": "owner"}}
    transport = SimpleNamespace(send=lambda *args: calls.append(args) or (status, body))

    def connect(environ):
        import os

        assert environ is os.environ
        return transport

    monkeypatch.setattr(KubeHttp, "in_cluster", connect)
    client = module.Kubernetes()
    if status in (200, 201):
        assert client.request("PUT", "/lease", body) == body
    elif status == 404:
        assert client.request("GET", "/lease") is None
        with pytest.raises(RuntimeError, match="404"):
            client.request("PUT", "/lease", body)
    elif status == 409:
        with pytest.raises(module.Conflict):
            client.request("PUT", "/lease", body)
    else:
        with pytest.raises(RuntimeError, match="500"):
            client.request("GET", "/lease")
    assert calls[0] == (("PUT", "/lease", body) if status in (200, 201, 409) else ("GET", "/lease", None))


def test_owner_retry_and_waiting_retry_preserve_the_same_lease(monkeypatch):
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    writes = len([call for call in cluster.calls if call[0] != "GET"])
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    assert len([call for call in cluster.calls if call[0] != "GET"]) == writes
    slept = []

    def recovered(seconds):
        assert not slept, "release did not free the lease for the waiting owner"
        slept.append(seconds)
        module.release(cluster, "default", "shared", "first", "hive", "own")

    monkeypatch.setattr(module.time, "sleep", recovered)
    module.acquire(cluster, "default", "shared", "next", cool_off_seconds=0)
    assert slept == [5]
    assert cluster.lease["spec"]["holderIdentity"] == "next"
    assert cluster.calls[-1][2]["metadata"]["resourceVersion"]


def test_missing_lease_and_missing_replacement_never_release_ownership():
    module = rollout()
    cluster = Cluster()
    with pytest.raises(RuntimeError, match="^only the rollout owner can release the lease$"):
        module.release(cluster, "default", "shared", "first", "hive", "own")
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    original = cluster.request
    cluster.request = lambda method, path, body=None: None if "deployments" in path else original(method, path, body)
    with pytest.raises(RuntimeError, match="^replacement hive is not serving; rollout ownership retained$"):
        module.release(cluster, "default", "shared", "first", "hive", "own")
    assert cluster.lease["spec"]["holderIdentity"] == "first"


def test_a_successful_release_clears_any_stale_release_failed_annotation():
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    cluster.lease["metadata"].setdefault("annotations", {})[module.RELEASE_FAILED_ANNOTATION] = "1"
    module.release(cluster, "default", "shared", "first", "hive", "own")
    assert module.RELEASE_FAILED_ANNOTATION not in cluster.lease["metadata"]["annotations"]


@pytest.mark.parametrize("action", ["acquire", "release", "ready"])
def test_hook_entrypoint_routes_to_the_exclusive_protocol(monkeypatch, tmp_path, action):
    import sys

    module = rollout()
    cluster = Cluster()
    monkeypatch.setattr(module, "Kubernetes", lambda: cluster)
    monkeypatch.setattr(
        sys, "argv", ["rollout", action, "--owner", "first", "--hive-namespace", "hive", "--deployment", "own"]
    )
    if action == "release":
        clocked(monkeypatch, module)
        module.acquire(cluster, "default", "agentihooks-hive-rollout", "first", timeout=0)
    if action == "ready":
        marker = tmp_path / "ready"
        monkeypatch.setenv("HIVE_READY_FILE", str(marker))
        with pytest.raises(SystemExit) as stopped:
            module.main()
        assert stopped.value.code == 1
        marker.touch()
        with pytest.raises(SystemExit) as stopped:
            module.main()
        assert stopped.value.code == 0
        assert cluster.calls == []
    else:
        module.main()
        assert cluster.lease["spec"]["holderIdentity"] == ("first" if action == "acquire" else "")
        assert len(pod_reads(cluster)) == (25 if action == "release" else 1)


def test_kubernetes_creation_uses_the_exact_lease_envelope_and_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    monkeypatch.setattr(module.time, "time", lambda: 1794215510.407518)
    module.acquire(cluster, "rolls", "capacity", "hive/app", timeout=0)
    assert cluster.calls == [
        ("GET", "/apis/coordination.k8s.io/v1/namespaces/rolls/leases/capacity", None),
        (
            "POST",
            "/apis/coordination.k8s.io/v1/namespaces/rolls/leases",
            {
                "apiVersion": "coordination.k8s.io/v1",
                "kind": "Lease",
                "metadata": {
                    "name": "capacity",
                    "namespace": "rolls",
                    "annotations": {
                        "agentihooks.io/rollout-hives": '{"hive/app": {"since": 1794215510.407518, '
                        '"seen": 1794215510.407518, "workers": null}}'
                    },
                },
                "spec": {
                    "holderIdentity": "hive/app",
                    "leaseDurationSeconds": 3600,
                    "renewTime": "2026-11-09T09:11:50.407518Z",
                },
            },
        ),
    ]


def test_unobserved_and_zero_capacity_deployments_never_count_as_serving():
    module = rollout()
    template = Cluster().request("GET", "/apis/apps/v1/namespaces/hive/deployments/own")
    defaulted = copy.deepcopy(template)
    del defaulted["spec"]["replicas"]
    assert module.serving(defaulted)
    two = copy.deepcopy(template)
    two["spec"]["replicas"] = 2
    two["status"].update(updatedReplicas=2, readyReplicas=2, availableReplicas=2)
    assert module.serving(two)
    zero = copy.deepcopy(template)
    zero["spec"]["replicas"] = 0
    zero["status"].update(updatedReplicas=0, readyReplicas=0, availableReplicas=0)
    assert not module.serving(zero)
    absent = copy.deepcopy(template)
    del absent["status"]
    assert not module.serving(absent)
    unobserved = copy.deepcopy(template)
    unobserved["metadata"]["generation"] = 1
    del unobserved["status"]["observedGeneration"]
    assert not module.serving(unobserved)
    for field in ("readyReplicas", "availableReplicas", "updatedReplicas"):
        partial = copy.deepcopy(template)
        del partial["status"][field]
        assert not module.serving(partial)


@pytest.mark.parametrize("timeout", [None, 0])
def test_ownership_wait_ends_at_the_exact_deadline(monkeypatch: pytest.MonkeyPatch, timeout: int | None) -> None:
    module = rollout()
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    ticks = iter([0, module.ACQUIRE_SECONDS if timeout is None else 0])
    monkeypatch.setattr(module.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(module.time, "sleep", lambda seconds: pytest.fail("slept beyond the acquisition deadline"))
    kwargs = {} if timeout is None else {"timeout": timeout}
    with pytest.raises(TimeoutError) as failed:
        module.acquire(cluster, "default", "shared", "second", **kwargs)
    assert str(failed.value) == "another hive rollout owns the lease; no workload was changed"
    assert cluster.lease["spec"]["holderIdentity"] == "first"


def test_resource_names_are_quoted_as_single_url_segments():
    module = rollout()
    assert (
        module.lease_path("team/one", "roll/two")
        == "/apis/coordination.k8s.io/v1/namespaces/team%2Fone/leases/roll%2Ftwo"
    )
    cluster = Cluster()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "team/one", "hive/two")
    assert ("GET", "/apis/apps/v1/namespaces/team%2Fone/deployments/hive%2Ftwo") in [call[:2] for call in cluster.calls]


@pytest.mark.feature("hive-rollout-staggered-cooloff")
@pytest.mark.parametrize("action", ["acquire", "release", "abandon", "clear"])
def test_hook_cli_defaults_and_overrides_reach_the_protocol(monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    import sys

    module = rollout()
    api, calls = object(), []
    monkeypatch.setattr(module, "Kubernetes", lambda **kwargs: api)
    monkeypatch.setattr(module, action, lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(module, "unpause_restamped", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["rollout", action])
    module.main()
    defaults = (api, "default", "agentihooks-hive-rollout", "")
    if action == "acquire":
        expected = (
            defaults,
            {"cool_off_seconds": module.DEFAULT_COOL_OFF_SECONDS, "hive": module.Hive()},
        )
    elif action == "release":
        expected = (
            (*defaults, "", ""),
            {"start_probe_seconds": module.DEFAULT_START_PROBE_SECONDS, "serving_wait_seconds": 0},
        )
    elif action == "abandon":
        expected = ((*defaults, module.Hive()), {})
    else:
        expected = (defaults, {})
    assert calls == [expected]
    calls.clear()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "rollout",
            action,
            "--namespace",
            "rolls",
            "--name",
            "shared",
            "--owner",
            "hive/app",
            "--hive-namespace",
            "workers",
            "--deployment",
            "one,two",
            "--cool-off-seconds",
            "60",
            "--start-probe-seconds",
            "30",
            "--serving-wait-seconds",
            "90",
        ],
    )
    module.main()
    override = (api, "rolls", "shared", "hive/app")
    if action == "acquire":
        expected = (override, {"cool_off_seconds": 60, "hive": module.Hive("workers", workers="one,two")})
    elif action == "release":
        expected = ((*override, "workers", "one,two"), {"start_probe_seconds": 30, "serving_wait_seconds": 90})
    elif action == "abandon":
        expected = ((*override, module.Hive("workers", workers="one,two")), {})
    else:
        expected = (override, {})
    assert calls == [expected]


def test_unknown_hook_actions_never_contact_kubernetes(monkeypatch):
    import sys

    module = rollout()
    monkeypatch.setattr(module, "Kubernetes", lambda: pytest.fail("invalid action contacted Kubernetes"))
    monkeypatch.setattr(sys, "argv", ["rollout", "unknown"])
    with pytest.raises(SystemExit) as failed:
        module.main()
    assert failed.value.code == 2


PROBE_FAILED = "^replacement hive failed its start probe; rollout ownership retained$"


def pod_reads(cluster: Cluster) -> list[str]:
    return [path for method, path, _ in cluster.calls if "/pods?" in path]


@pytest.mark.feature("hive-rollout-start-probe")
def test_a_steady_hive_is_stamped_healthy_only_at_the_end_of_its_whole_start_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = clocked(monkeypatch, module)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert clock.sleeps == [5] * 24
    assert len(pod_reads(cluster)) == 25
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert cluster.lease["metadata"]["annotations"][module.HEALTHY_ANNOTATION] == "1120.0"


@pytest.mark.feature("hive-rollout-start-probe")
def test_a_planted_hive_that_restarts_in_its_start_probe_keeps_the_lease_and_halts_the_next_hive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = clocked(monkeypatch, module)
    cluster.pod_reads = [[pod("worker-a")], [pod("worker-a")], [pod("worker-a", restarts=1)]]
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(RuntimeError, match=PROBE_FAILED):
        module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert clock.sleeps == [5, 5]
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == module.START_PROBE_FAILED_MARK
    assert module.HEALTHY_ANNOTATION not in cluster.lease["metadata"]["annotations"]
    module.abandon(cluster, "default", "shared", "first")
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    clock.now += module.LEASE_SECONDS + 1
    with pytest.raises(module.Halted):
        module.acquire(cluster, "default", "shared", "second", timeout=0, hive=module.Hive("second-hive"))
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert [event["involvedObject"]["name"] for event in cluster.events] == ["second-hive"]


@pytest.mark.feature("hive-rollout-start-probe")
def test_a_release_retried_after_a_failed_start_probe_keeps_the_lease_held_and_unstamped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    clocked(monkeypatch, module)
    cluster.pod_reads = [[pod("worker-a")], [pod("worker-a")], [pod("worker-a", restarts=1)]]
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(RuntimeError, match=PROBE_FAILED):
        module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    failed = copy.deepcopy(cluster.lease)
    reads = len(pod_reads(cluster))
    cluster.pod_reads = [[pod("worker-a", restarts=1)]]
    for _ in range(3):
        with pytest.raises(RuntimeError, match=PROBE_FAILED):
            module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert cluster.lease == failed
    assert len(pod_reads(cluster)) == reads
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == module.START_PROBE_FAILED_MARK
    assert module.HEALTHY_ANNOTATION not in cluster.lease["metadata"]["annotations"]


@pytest.mark.feature("hive-rollout-start-probe")
def test_a_refused_read_in_the_start_probe_marks_the_lease_one_so_a_retry_can_still_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    clocked(monkeypatch, module)
    original = cluster.request
    refusals = [1]

    def refused_once(method: str, path: str, body: Any = None) -> Any:
        if "/pods?" in path and len(pod_reads(cluster)) == 1 and refusals:
            refusals.pop()
            cluster.calls.append((method, path, body))
            raise RuntimeError("Kubernetes refused rollout request: 500")
        return original(method, path, body)

    module.acquire(cluster, "default", "shared", "first", timeout=0)
    cluster.request = refused_once
    with pytest.raises(RuntimeError, match="^Kubernetes refused rollout request: 500$"):
        module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"
    module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert module.RELEASE_FAILED_ANNOTATION not in cluster.lease["metadata"]["annotations"]
    assert module.HEALTHY_ANNOTATION in cluster.lease["metadata"]["annotations"]


@pytest.mark.feature("hive-rollout-start-probe")
def test_a_pod_gone_unready_at_a_later_reading_marks_the_lease_for_good(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clocked(monkeypatch, module)
    cluster.pod_reads = [[pod("worker-a")], [pod("worker-a", ready="False")]]
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(RuntimeError, match=PROBE_FAILED):
        module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == module.START_PROBE_FAILED_MARK


@pytest.mark.feature("hive-rollout-start-probe")
def test_a_pod_replaced_in_the_start_probe_fails_it(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clocked(monkeypatch, module)
    cluster.pod_reads = [[pod("worker-a")], [pod("worker-b")]]
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(RuntimeError, match=PROBE_FAILED):
        module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == module.START_PROBE_FAILED_MARK


@pytest.mark.feature("hive-rollout-start-probe")
@pytest.mark.parametrize(
    "unstarted",
    [
        pod("worker-a", phase="Pending"),
        pod("worker-a", ready="False"),
        pod("worker-a", containers=(True, False)),
        pod("worker-a", containers=()),
        pod("worker-a", deleting=True),
    ],
)
def test_a_current_pod_that_is_not_running_and_ready_fails_the_start_probe_at_once(
    monkeypatch: pytest.MonkeyPatch, unstarted: dict[str, Any]
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = clocked(monkeypatch, module)
    cluster.pod_reads = [[pod("worker-b"), unstarted]]
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(RuntimeError, match=PROBE_FAILED):
        module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert clock.sleeps == []
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"


@pytest.mark.feature("hive-rollout-start-probe")
def test_a_pod_not_ready_at_the_first_reading_leaves_the_lease_for_a_passing_retry_to_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = clocked(monkeypatch, module)
    cluster.pod_reads = [[pod("worker-a", ready="False")], [pod("worker-a")]]
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(RuntimeError, match=PROBE_FAILED):
        module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"
    assert module.HEALTHY_ANNOTATION not in cluster.lease["metadata"]["annotations"]
    module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert clock.sleeps == [5] * 24
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert module.RELEASE_FAILED_ANNOTATION not in cluster.lease["metadata"]["annotations"]
    assert cluster.lease["metadata"]["annotations"][module.HEALTHY_ANNOTATION] == "1120.0"


@pytest.mark.feature("hive-rollout-start-probe")
def test_pods_of_an_old_replica_set_never_fail_the_start_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clocked(monkeypatch, module)
    old = [pod("worker-old", owner="old", ready="False", restarts=3, deleting=True)]
    cluster.pod_reads = [[pod("worker-a"), *old], [pod("worker-a")]]
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=10)
    assert cluster.lease["spec"]["holderIdentity"] == ""


@pytest.mark.feature("hive-rollout-start-probe")
@pytest.mark.parametrize(
    ("replica_sets", "pods"),
    [
        ([replica_set("current", "2"), replica_set("old", "1")], [pod("worker-old", owner="old")]),
        ([replica_set("old", "1")], [pod("worker-a")]),
        ([replica_set("current", "2"), replica_set("twin", "2")], [pod("worker-a")]),
    ],
)
def test_a_hive_with_no_current_replica_set_pod_fails_the_start_probe(
    monkeypatch: pytest.MonkeyPatch, replica_sets: list[Any], pods: list[Any]
) -> None:
    module = rollout()
    cluster = Cluster()
    clocked(monkeypatch, module)
    cluster.replica_sets = replica_sets
    cluster.pod_reads = [pods]
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(RuntimeError, match=PROBE_FAILED):
        module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=120)
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"


@pytest.mark.feature("hive-rollout-start-probe")
def test_the_start_probe_reads_once_more_at_its_exact_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clock = clocked(monkeypatch, module)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=7)
    assert clock.sleeps == [5, 2]
    assert len(pod_reads(cluster)) == 3
    assert cluster.lease["metadata"]["annotations"][module.HEALTHY_ANNOTATION] == "1007.0"


@pytest.mark.feature("hive-rollout-start-probe")
def test_a_release_without_a_start_probe_reads_no_pod(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clock = clocked(monkeypatch, module)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "hive", "own")
    assert pod_reads(cluster) == []
    assert clock.sleeps == []
    assert cluster.lease["spec"]["holderIdentity"] == ""


@pytest.mark.feature("hive-rollout-start-probe")
def test_the_start_probe_checks_every_worker_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clocked(monkeypatch, module)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "hive", "one,two", start_probe_seconds=5)
    assert len(pod_reads(cluster)) == 4


@pytest.mark.feature("hive-rollout-start-probe")
@pytest.mark.parametrize(("seconds", "sleeps"), [(1, [1]), (6, [5, 1])])
def test_the_start_probe_holds_its_last_second(
    monkeypatch: pytest.MonkeyPatch, seconds: int, sleeps: list[float]
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = clocked(monkeypatch, module)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    module.release(cluster, "default", "shared", "first", "hive", "own", start_probe_seconds=seconds)
    assert clock.sleeps == sleeps
    assert len(pod_reads(cluster)) == len(sleeps) + 1


@pytest.mark.feature("hive-rollout-start-probe")
def test_restarts_count_every_container_and_a_missing_count_as_none() -> None:
    module = rollout()
    pod = {"status": {"containerStatuses": [{"name": "a"}, {"name": "b", "restartCount": 2}]}}
    assert module.restarts(pod) == 2
    assert module.restarts({"status": {}}) == 0


MEMBERS = "statefulsets/hive-worker-hive"


def member(index: int, uid: str, revision: str = "new", **fields: Any) -> dict[str, Any]:
    found = pod(f"hive-worker-hive-{index}", owner="members", **fields)
    found["metadata"] |= {"uid": uid, "labels": {"controller-revision-hash": revision}}
    return found


class TwoPods(Cluster):
    def __init__(self) -> None:
        super().__init__()
        self.status = {"observedGeneration": 2, "updatedReplicas": 2, "readyReplicas": 2, "availableReplicas": 2}
        self.pod_reads = [[member(0, "a"), member(1, "b")]]

    def request(self, method: str, path: str, body: Any = None) -> Any:
        if path != "/apis/apps/v1/namespaces/hive/statefulsets/hive-worker-hive":
            return super().request(method, path, body)
        assert method == "GET"
        self.calls.append((method, path, None))
        return {
            "kind": "StatefulSet",
            "metadata": {"name": "hive-worker-hive", "namespace": "hive", "generation": 2, "uid": "members"},
            "spec": {"replicas": 2, "selector": {"matchLabels": {"app": "worker"}}},
            "status": {**self.status, "currentRevision": "new", "updateRevision": "new"},
        }


@pytest.mark.feature("hive-two-pods")
def test_a_two_pod_hive_frees_the_lease_only_once_both_pods_serve(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    clocked(monkeypatch, module)
    cluster = TwoPods()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    cluster.status["updatedReplicas"] = 1
    with pytest.raises(RuntimeError, match="^replacement hive is not serving; rollout ownership retained$"):
        module.release(cluster, "default", "shared", "first", "hive", MEMBERS, start_probe_seconds=10)
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    cluster.status["updatedReplicas"] = 2
    module.release(cluster, "default", "shared", "first", "hive", MEMBERS, start_probe_seconds=10)
    assert cluster.lease["spec"]["holderIdentity"] == ""


@pytest.mark.feature("hive-two-pods")
@pytest.mark.parametrize(
    "later",
    [
        pytest.param([member(0, "a"), member(1, "c")], id="a new pod under the old name"),
        pytest.param([member(0, "a"), member(1, "b", restarts=1)], id="a restarted pod"),
        pytest.param([member(0, "a")], id="a lost pod"),
    ],
)
def test_a_pod_of_two_that_changes_in_the_start_probe_keeps_the_lease(
    monkeypatch: pytest.MonkeyPatch, later: list[dict[str, Any]]
) -> None:
    module = rollout()
    clocked(monkeypatch, module)
    cluster = TwoPods()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    cluster.pod_reads = [cluster.pod_reads[0], later]
    with pytest.raises(module.ProbeFailed):
        module.release(cluster, "default", "shared", "first", "hive", MEMBERS, start_probe_seconds=10)
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == module.START_PROBE_FAILED_MARK


@pytest.mark.feature("hive-two-pods")
@pytest.mark.parametrize(
    "pods",
    [
        pytest.param([member(0, "a", "old"), member(1, "b")], id="a pod of the old revision"),
        pytest.param([member(0, "a"), member(1, "b", ready="False")], id="a pod not ready"),
        pytest.param([member(1, "b")], id="one pod of two"),
    ],
)
def test_the_first_reading_of_two_pods_wants_both_on_the_new_revision(
    monkeypatch: pytest.MonkeyPatch, pods: list[dict[str, Any]]
) -> None:
    module = rollout()
    clocked(monkeypatch, module)
    cluster = TwoPods()
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    cluster.pod_reads = [pods]
    with pytest.raises(RuntimeError, match=module.PROBE_FAILED):
        module.release(cluster, "default", "shared", "first", "hive", MEMBERS, start_probe_seconds=10)
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"


@pytest.mark.feature("hive-two-pods")
def test_an_update_of_two_pods_starts_a_cool_off_although_the_names_stay(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    clocked(monkeypatch, module)
    cluster = TwoPods()
    hive = module.Hive("hive", workers=MEMBERS)
    module.acquire(cluster, "default", "shared", "first", timeout=0, hive=hive)
    module.release(cluster, "default", "shared", "first", "hive", MEMBERS)
    assert module.HEALTHY_ANNOTATION not in cluster.lease["metadata"].get("annotations", {})
    module.acquire(cluster, "default", "shared", "first", timeout=0, hive=hive)
    cluster.pod_reads = [[member(0, "c"), member(1, "d")]]
    module.release(cluster, "default", "shared", "first", "hive", MEMBERS)
    assert module.HEALTHY_ANNOTATION in cluster.lease["metadata"]["annotations"]


@pytest.mark.feature("hive-two-pods")
def test_a_two_pod_hive_is_never_restamped_or_unpaused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = rollout()
    monkeypatch.setattr(module, "own_image", lambda *args: "digest")
    cluster = TwoPods()
    module.keep(cluster, "hive", MEMBERS, "2.17.1")
    module.unpause_restamped(cluster, "hive", MEMBERS)
    assert cluster.calls == []
    assert capsys.readouterr().out == (
        "hive worker statefulsets/hive-worker-hive not kept: a StatefulSet restarts its pods for every release\n"
    )


@pytest.mark.feature("hive-two-pods")
def test_a_two_pod_hive_holds_the_lease_for_both_pods_and_waits_as_much_longer(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    clock = clocked(monkeypatch, module)
    cluster = TwoPods()
    hive = module.Hive("hive", workers=MEMBERS, lease_seconds=5400)
    module.acquire(cluster, "default", "shared", "first", hive=hive)
    assert cluster.lease["spec"]["leaseDurationSeconds"] == 5400
    clock.now += module.LEASE_SECONDS + 1
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "second", timeout=0)
    clock.now += 5400 - module.LEASE_SECONDS
    with pytest.raises(module.Halted, match="still held by first past its 5400s lease limit"):
        module.acquire(cluster, "default", "shared", "second", timeout=0)

    cluster.lease["spec"]["leaseDurationSeconds"] = 100_000
    start = clock.now
    with pytest.raises(TimeoutError):
        module.acquire(cluster, "default", "shared", "second", timeout=0, hive=hive)
    assert clock.now - start == 5400 - module.LEASE_SECONDS


@pytest.mark.feature("hive-two-pods")
def test_the_acquire_hook_reads_its_lease_length_from_its_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    module = rollout()
    calls: list[Any] = []
    monkeypatch.setattr(module, "Kubernetes", lambda **kwargs: object())
    monkeypatch.setattr(module, "acquire", lambda *args, **kwargs: calls.append(kwargs["hive"]))
    monkeypatch.setattr(sys, "argv", ["rollout", "acquire", "--deployment", MEMBERS, "--lease-seconds", "5400"])
    module.main()
    assert calls == [module.Hive(workers=MEMBERS, lease_seconds=5400)]


class Draining(Cluster):
    """A hive whose old worker drains until serves_at, the moment its new worker serves."""

    def __init__(self, clock: Clock, serves_at: float) -> None:
        super().__init__()
        self.clock, self.serves_at = clock, serves_at

    def request(self, method: str, path: str, body: Any = None) -> Any:
        self.healthy = self.clock.now >= self.serves_at
        return super().request(method, path, body)


def release_hook(monkeypatch: pytest.MonkeyPatch, module: ModuleType, cluster: Cluster, wait: int) -> None:
    """Run the release Job's command once, as the chart writes it."""
    import sys

    monkeypatch.setattr(module, "Kubernetes", lambda: cluster)
    arguments = ["--namespace", "default", "--name", "shared", "--owner", "first", "--hive-namespace", "hive"]
    probe = ["--deployment", "own", "--start-probe-seconds", "120", "--serving-wait-seconds", str(wait)]
    monkeypatch.setattr(sys, "argv", ["rollout", "release", *arguments, *probe])
    module.main()


@pytest.mark.feature("hive-release-waits-for-the-drain")
def test_a_release_started_in_the_drain_waits_for_the_new_worker_and_frees_the_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    clock = clocked(monkeypatch, module)
    cluster = Draining(clock, clock.now + 1230 + 85)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    release_hook(monkeypatch, module, cluster, 2100)
    assert clock.sleeps == [5] * (263 + 24)
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert cluster.lease["metadata"]["annotations"] == {module.HEALTHY_ANNOTATION: "2435.0"}


@pytest.mark.feature("hive-release-waits-for-the-drain")
@pytest.mark.parametrize("wait", [7, 2100])
def test_a_worker_that_never_serves_ends_the_wait_at_its_limit_and_keeps_the_lease(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wait: int
) -> None:
    module = rollout()
    clock = clocked(monkeypatch, module)
    cluster = Draining(clock, float("inf"))
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    with pytest.raises(SystemExit) as stopped:
        release_hook(monkeypatch, module, cluster, wait)
    assert stopped.value.code == module.NEVER_SERVED_EXIT == 75
    assert "replacement hive is not serving; rollout ownership retained" in capsys.readouterr().out
    assert clock.now == 1000 + wait
    module.abandon(cluster, "default", "shared", "first")
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"


@pytest.mark.feature("hive-release-waits-for-the-drain")
def test_a_worker_that_restarts_after_the_wait_still_keeps_the_lease_for_good(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    clock = clocked(monkeypatch, module)
    cluster = Draining(clock, clock.now + 600)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    cluster.pod_reads = [[pod("worker-a")], [pod("worker-a", restarts=1)]]
    with pytest.raises(module.ProbeFailed, match=PROBE_FAILED):
        release_hook(monkeypatch, module, cluster, 2100)
    assert cluster.lease["spec"]["holderIdentity"] == "first"
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == module.START_PROBE_FAILED_MARK


@pytest.mark.feature("hive-release-waits-for-the-drain")
def test_a_refused_read_in_the_wait_fails_the_try_so_the_job_can_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    clock = clocked(monkeypatch, module)
    cluster = Draining(clock, clock.now + 600)
    module.acquire(cluster, "default", "shared", "first", timeout=0)
    answered = cluster.request

    def refused(method: str, path: str, body: Any = None) -> Any:
        if "deployments" in path and clock.now == 1300:
            raise RuntimeError("Kubernetes refused rollout request: 500")
        return answered(method, path, body)

    monkeypatch.setattr(cluster, "request", refused)
    with pytest.raises(RuntimeError, match="^Kubernetes refused rollout request: 500$"):
        release_hook(monkeypatch, module, cluster, 2100)
    assert cluster.lease["metadata"]["annotations"][module.RELEASE_FAILED_ANNOTATION] == "1"
    clock.now += 10
    release_hook(monkeypatch, module, cluster, 2100)
    assert cluster.lease["spec"]["holderIdentity"] == ""
