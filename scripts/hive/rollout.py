import argparse
import json
import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any, ParamSpec
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

Json = dict[str, Any]
Waiters = dict[str, dict[str, float]]
P = ParamSpec("P")
LEASE_SECONDS = 3600
ACQUIRE_SECONDS = LEASE_SECONDS + 1800


DEFAULT_COOL_OFF_SECONDS = 1800
DEFAULT_START_PROBE_SECONDS = 120
PROBE_INTERVAL_SECONDS = 5
PROBE_FAILED = "replacement hive failed its start probe; rollout ownership retained"
OUTCOME_UNRECORDED = "the earlier release outcome was never recorded; rollout ownership retained"
HEALTHY_ANNOTATION = "agentihooks.io/healthy-at"
RELEASE_FAILED_ANNOTATION = "agentihooks.io/release-failed"
WAITERS_ANNOTATION = "agentihooks.io/rollout-waiters"
WAITER_RENEW_SECONDS = 60
HIVES_ANNOTATION = "agentihooks.io/rollout-hives"
HIVE_RECORD_SECONDS = 86400
START_PROBE_FAILED_MARK = "start-probe"
CHECKING_MARK = "checking"
RELEASE_ANNOTATION = "agentihooks.io/release"
REVISION_ANNOTATION = "deployment.kubernetes.io/revision"
REVISION_LABEL = "controller-revision-hash"
JOB_NAME_LABEL = "batch.kubernetes.io/job-name"
STATEFUL_SET = "statefulsets/"
RESTAMP_PAUSED_ANNOTATION = "agentihooks.io/restamp-paused"
SETTLE_ATTEMPTS = 60
OWN_IMAGE_ATTEMPTS = 30
WRITE_ATTEMPTS = 3
WINDOW_CLOSED_EXIT = 75
NEVER_SERVED_EXIT = 75
SERVING_WAIT_ENV = "SERVING_WAIT_SECONDS"


class Conflict(Exception):
    pass


class ProbeFailed(RuntimeError):
    """A hive's start probe saw a pod that was not started, was replaced or restarted."""


class NeverServed(RuntimeError):
    """A worker of the hive did not serve before the release's wait ran out."""


class Halted(Exception):
    """A hive's rollout lease sat past its lease limit with no confirmed healthy release; the rollout stops here."""


def kubectl_send(method: str, path: str, body: Json | None = None) -> tuple[int, Json]:
    command = ["kubectl", {"GET": "get", "PUT": "replace"}[method], "--raw", path, "--request-timeout=10s"]
    if body is not None:
        command.extend(["-f", "-"])
    result = subprocess.run(
        command,
        input=json.dumps(body) if body is not None else None,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if result.returncode:
        if "(NotFound)" in result.stderr:
            return 404, {}
        if "(Conflict)" in result.stderr:
            return 409, {}
        raise RuntimeError("kubectl refused rollout request")
    return 200, json.loads(result.stdout)


class WindowClosed(Exception):
    """The hive's sync window has no room left for the rollout; the acquire took no lease."""


@dataclass(frozen=True)
class SyncWindow:
    """An Argo CD sync window without overrun: its cron schedule, length and time zone, and the rollout it must fit."""

    schedule: str
    seconds: int
    time_zone: str
    budget: int


def window_room(window: SyncWindow, now: float) -> float:
    """Seconds left at now in the latest opening of window's schedule at or before now, negative once it has
    closed."""
    from croniter import croniter

    start = datetime.fromtimestamp(now, ZoneInfo(window.time_zone))
    opened: datetime = croniter(window.schedule, start + timedelta.resolution).get_prev(datetime)
    return opened.timestamp() + window.seconds - now


def has_room(window: SyncWindow | None, now: float) -> bool:
    """Tell whether a rollout started at now finishes inside window; always True with no window."""
    return window is None or window_room(window, now) >= window.budget


def readable_window(schedule: str, time_zone: str) -> bool:
    """Tell whether schedule is a five field cron expression and time_zone a known time zone."""
    from croniter import croniter

    try:
        ZoneInfo(time_zone)
    except (ValueError, ZoneInfoNotFoundError):
        return False
    return len(schedule.split()) == 5 and croniter.is_valid(schedule)


@dataclass(frozen=True)
class Hive:
    """The hive taking the lease: the namespace its halt alert goes to, the sync window its sync runs in, its
    workers separated by commas, a Deployment by its name and a StatefulSet as statefulsets/NAME, and how long it holds
    the lease."""

    namespace: str = ""
    window: SyncWindow | None = None
    workers: str = ""
    lease_seconds: int = LEASE_SECONDS


NO_HIVE = Hive()


class Kubernetes:
    def __init__(self, *, local: bool = False) -> None:
        from scripts.swarm_v2.kubernetes.client import KubeHttp

        self.send: Callable[[str, str, Json | None], tuple[int, Json]] = (
            kubectl_send if local else KubeHttp.in_cluster(os.environ).send
        )

    def request(self, method: str, path: str, body: Json | None = None) -> Json | None:
        status, result = self.send(method, path, body)
        if status == 409:
            raise Conflict()
        if status == 404 and method == "GET":
            return None
        if status not in (200, 201):
            raise RuntimeError(f"Kubernetes refused rollout request: {status}")
        return result


def serving(deployment: Json) -> bool:
    replicas = deployment["spec"].get("replicas", 1)
    status = deployment.get("status", {})
    return (
        replicas > 0
        and status.get("observedGeneration", 0) >= deployment["metadata"]["generation"]
        and all(status.get(key, 0) == replicas for key in ("updatedReplicas", "readyReplicas", "availableReplicas"))
    )


def all_serving(api: Kubernetes, namespace: str, deployments: str) -> bool:
    """Tell whether every named worker is there and serving."""
    found = [api.request("GET", worker_path(namespace, name)) for name in deployments.split(",") if name]
    return all(item is not None and serving(item) for item in found)


def lease_path(namespace: str, name: str) -> str:
    return f"/apis/coordination.k8s.io/v1/namespaces/{quote(namespace, safe='')}/leases/{quote(name, safe='')}"


def micro_time(seconds: float) -> str:
    """Render epoch seconds as a Kubernetes MicroTime string."""
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def expired(spec: Json, now: float) -> bool:
    """Tell whether a held lease has passed its renew time plus its duration."""
    renewed, duration = spec.get("renewTime"), spec.get("leaseDurationSeconds")
    if not renewed or not duration:
        return False
    return now > datetime.strptime(renewed, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC).timestamp() + duration


def healthy_at(lease: Json | None) -> float | None:
    """Epoch seconds the lease last recorded a confirmed-healthy release, None when it never has."""
    if lease is None:
        return None
    metadata: Json = lease.get("metadata") or {}
    annotations: Json = metadata.get("annotations") or {}
    value: Any = annotations.get(HEALTHY_ANNOTATION)
    return float(value) if value else None


def alert(api: Kubernetes, hive_namespace: str, owner: str, message: str) -> None:
    """Raise a Warning Event in hive_namespace so the swarm master sees a halted rollout; never masks a Halted."""
    now = micro_time(time.time())
    event = {
        "apiVersion": "v1",
        "kind": "Event",
        "metadata": {"generateName": "hive-rollout-halted-", "namespace": hive_namespace},
        "involvedObject": {"apiVersion": "v1", "kind": "Namespace", "name": hive_namespace},
        "reason": "HiveRolloutHalted",
        "message": message,
        "type": "Warning",
        "source": {"component": owner},
        "firstTimestamp": now,
        "lastTimestamp": now,
        "count": 1,
    }
    try:
        api.request("POST", f"/api/v1/namespaces/{quote(hive_namespace, safe='')}/events", event)  # pragma: no mutate
    except (RuntimeError, Conflict, OSError):
        pass


def retry_conflicts(operation: Callable[P, None]) -> Callable[P, None]:
    @wraps(operation)
    def retry(*args: P.args, **kwargs: P.kwargs) -> None:
        for attempt in range(WRITE_ATTEMPTS):
            try:
                operation(*args, **kwargs)
                return
            except Conflict:
                if attempt + 1 == WRITE_ATTEMPTS:
                    raise

    return retry


def live_waiters(lease: Json | None, owner: str, now: float) -> Waiters:
    annotations = (lease or {}).get("metadata", {}).get("annotations", {})
    recorded: Waiters = json.loads(annotations.get(WAITERS_ANNOTATION, "{}"))
    waiting = {name: stamp for name, stamp in recorded.items() if now - stamp["renewed"] <= LEASE_SECONDS}
    stamp = waiting.setdefault(owner, {"started": now, "renewed": now})
    if now - stamp["renewed"] >= WAITER_RENEW_SECONDS:
        stamp["renewed"] = now
    return waiting


def wait_turn(waiting: Waiters, owner: str) -> bool:
    return min(waiting, key=lambda name: (waiting[name]["started"], name)) == owner


def hive_records(lease: Json | None, now: float) -> dict[str, Json]:
    """Read what the lease keeps of each hive until it finishes a turn: since, the start of its first wait, seen, and
    workers, its worker pods before that turn. A hive not seen for HIVE_RECORD_SECONDS is left out, so the next write
    drops it."""
    metadata: Json = (lease or {}).get("metadata") or {}
    annotations: Json = metadata.get("annotations") or {}
    recorded: dict[str, Json] = json.loads(annotations.get(HIVES_ANNOTATION, "{}"))
    return {name: record for name, record in recorded.items() if now - record["seen"] <= HIVE_RECORD_SECONDS}


def keep_place(records: dict[str, Json], waiting: Waiters, owner: str) -> Json:
    """Start owner's live waiter entry at its first wait and return its record. The order is read from the waiter
    entries alone, so a hook image that does not know the records reads the same order."""
    stamp = waiting[owner]
    record = records.setdefault(owner, {"since": stamp["started"]})
    record["since"] = stamp["started"] = min(record["since"], stamp["started"])
    record["seen"] = stamp["renewed"]
    return record


def store_entries(lease: Json, name: str, entries: Json) -> bool:
    annotations = lease["metadata"].setdefault("annotations", {})
    before = annotations.get(name)
    if entries:
        annotations[name] = json.dumps(entries)
    else:
        annotations.pop(name, None)
    if not annotations:
        lease["metadata"].pop("annotations")
    return before != annotations.get(name)


@retry_conflicts
def leave_waiter(api: Kubernetes, path: str, owner: str) -> None:
    lease = api.request("GET", path)
    if lease is None:
        return
    annotations = lease["metadata"].get("annotations", {})
    waiting: Waiters = json.loads(annotations.get(WAITERS_ANNOTATION, "{}"))
    if owner in waiting:
        waiting.pop(owner)
        store_entries(lease, WAITERS_ANNOTATION, waiting)
        api.request("PUT", path, lease)


def cooled(lease: Json | None, now: float, cool_off_seconds: int) -> bool:
    if lease is not None and lease["spec"].get("holderIdentity"):
        return False
    healthy = healthy_at(lease)
    return healthy is None or now - healthy >= cool_off_seconds


def halt_expired(api: Kubernetes, lease: Json | None, now: float, hive: Hive, owner: str) -> None:
    if lease is None or not lease["spec"].get("holderIdentity") or not expired(lease["spec"], now):
        return
    holder, limit = lease["spec"]["holderIdentity"], lease["spec"]["leaseDurationSeconds"]
    message = (
        f"hive rollout lease is still held by {holder} past its {limit}s lease limit with no "
        "confirmed healthy release; halting the rollout for every later hive"
    )
    if hive.namespace:
        alert(api, hive.namespace, owner, message)
    raise Halted(message)


def acquire(
    api: Kubernetes,
    namespace: str,
    name: str,
    owner: str,
    timeout: int = ACQUIRE_SECONDS,
    cool_off_seconds: int = DEFAULT_COOL_OFF_SECONDS,
    hive: Hive = NO_HIVE,
) -> None:
    window = hive.window
    path = lease_path(namespace, name)
    deadline = time.monotonic() + timeout + hive.lease_seconds - LEASE_SECONDS
    try:
        while True:
            lease = api.request("GET", path)
            now = time.time()
            if lease is not None and lease["spec"].get("holderIdentity") == owner:
                if window is None or has_room(window, now):
                    return
                outcome = abandon_outcome(api, namespace, name, owner, hive)
                raise WindowClosed(
                    f"the hive sync window {window.schedule} {window.time_zone} of {window.seconds}s has no room left "
                    f"for a {window.budget}s rollout; {outcome}"
                )
            halt_expired(api, lease, now, hive, owner)
            if window is not None and not has_room(window, now):
                raise WindowClosed(
                    f"the hive sync window {window.schedule} {window.time_zone} of {window.seconds}s has no room left "
                    f"for a {window.budget}s rollout; no lease was taken"
                )
            waiting = live_waiters(lease, owner, now)
            records = hive_records(lease, now)
            record = keep_place(records, waiting, owner)
            wanted = lease or {
                "apiVersion": "coordination.k8s.io/v1",
                "kind": "Lease",
                "metadata": {"name": name, "namespace": namespace},
                "spec": {},
            }
            method, destination = ("PUT", path) if lease else ("POST", path.rsplit("/", 1)[0])
            try:
                if wait_turn(waiting, owner) and cooled(lease, now, cool_off_seconds) and has_room(window, now):
                    waiting.pop(owner)
                    record["seen"] = now
                    if "workers" not in record:
                        record["workers"] = worker_reading(api, hive.namespace, hive.workers)
                    store_entries(wanted, WAITERS_ANNOTATION, waiting)
                    store_entries(wanted, HIVES_ANNOTATION, records)
                    wanted["spec"].update(
                        holderIdentity=owner, leaseDurationSeconds=hive.lease_seconds, renewTime=micro_time(now)
                    )
                    api.request(method, destination, wanted)
                    return
                queued = store_entries(wanted, WAITERS_ANNOTATION, waiting)
                if store_entries(wanted, HIVES_ANNOTATION, records) or queued:
                    api.request(method, destination, wanted)
            except Conflict:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError("another hive rollout owns the lease; no workload was changed")
            time.sleep(5)
    except (WindowClosed, Halted):
        leave_waiter(api, path, owner)
        raise


@retry_conflicts
def abandon(api: Kubernetes, namespace: str, name: str, owner: str, hive: Hive = NO_HIVE) -> None:
    """Free the rollout lease after a sync failed before any release attempt; a failed release check keeps the
    lease held instead, so the master's recovery command is the only way to free it. A hive that acquire found started
    and that no longer serves keeps the lease too, marked 1, so a later sync of that hive that passes frees it."""
    path = lease_path(namespace, name)
    lease = api.request("GET", path)
    if lease is None or lease["spec"].get("holderIdentity") != owner:
        return
    metadata: Json = lease.get("metadata") or {}
    annotations: Json = metadata.get("annotations") or {}
    if annotations.get(RELEASE_FAILED_ANNOTATION):
        return
    pods_at_acquire = hive_records(lease, time.time()).get(owner, {}).get("workers")
    if pods_at_acquire and not all_serving(api, hive.namespace, hive.workers):
        annotations[RELEASE_FAILED_ANNOTATION] = "1"
    else:
        lease["spec"]["holderIdentity"] = ""
        annotations.pop(HEALTHY_ANNOTATION, None)
    api.request("PUT", path, lease)


def abandon_outcome(api: Kubernetes, namespace: str, name: str, owner: str, hive: Hive) -> str:
    """Abandon the rollout lease, then read it back and tell whether owner still holds it and in which state."""
    abandon(api, namespace, name, owner, hive)
    try:
        lease = api.request("GET", lease_path(namespace, name))
    except (RuntimeError, OSError):
        return f"the lease {namespace}/{name} could not be read back, so whether it was freed is unknown"
    if lease is None or lease["spec"].get("holderIdentity") != owner:
        return "the held lease was freed"
    metadata: Json = lease.get("metadata") or {}
    annotations: Json = metadata.get("annotations") or {}
    marker = annotations.get(RELEASE_FAILED_ANNOTATION)
    return f"the lease {namespace}/{name} is still held by {owner} with {RELEASE_FAILED_ANNOTATION}={marker}"


def owned_lease(api: Kubernetes, path: str, owner: str) -> Json:
    lease = api.request("GET", path)
    if lease is None or lease["spec"].get("holderIdentity") != owner:
        raise RuntimeError("only the rollout owner can release the lease")
    return lease


@retry_conflicts
def _mark_lease(api: Kubernetes, path: str, owner: str, marker: str) -> None:
    """Write marker as the lease's release-failed annotation; retries this write alone on a Conflict."""
    marked = owned_lease(api, path, owner)
    marked["metadata"].setdefault("annotations", {})[RELEASE_FAILED_ANNOTATION] = marker
    api.request("PUT", path, marked)


def other_release_alive(api: Kubernetes, hive_namespace: str) -> bool:
    """Tell whether another pod of this release's own Job has not ended, reading its own pod, named by POD_NAME, for
    the Job's name; True when POD_NAME is unset or that pod is gone, so an unknown release never takes over a mark."""
    pod_name = os.environ.get("POD_NAME")
    own = api.request("GET", core_path(hive_namespace, "pods", pod_name)) if pod_name else None
    if own is None:
        return True
    selector = quote(f"{JOB_NAME_LABEL}={own['metadata']['labels'][JOB_NAME_LABEL]}", safe="")
    listed: Json = api.request("GET", core_path(hive_namespace, "pods") + f"?labelSelector={selector}") or {}
    pods: list[Json] = listed.get("items") or []
    return any(
        pod["metadata"]["name"] != pod_name and pod["status"].get("phase") not in ("Succeeded", "Failed")
        for pod in pods
    )


def wait_serving(api: Kubernetes, namespace: str, deployments: str, seconds: float) -> list[Json]:
    """Return every named worker once all of them serve, reading them every PROBE_INTERVAL_SECONDS for at most seconds
    and once more at the end, because Argo CD can start the release while an old worker still drains; raises NeverServed
    when one is missing or not serving at that last reading."""
    paths = [worker_path(namespace, name) for name in deployments.split(",")]

    def serving_now() -> list[Json]:
        found = [api.request("GET", path) for path in paths]
        return [item for item in found if item is not None and serving(item)]

    deadline = time.monotonic() + seconds
    while len(workers := serving_now()) < len(paths):
        left = deadline - time.monotonic()
        if left <= 0:
            raise NeverServed("replacement hive is not serving; rollout ownership retained")
        time.sleep(min(PROBE_INTERVAL_SECONDS, left))
    return workers


def release(
    api: Kubernetes,
    namespace: str,
    name: str,
    owner: str,
    hive_namespace: str,
    deployment: str,
    start_probe_seconds: float = 0,
) -> None:
    """Free the rollout lease and record it confirmed-healthy, once every named deployment is serving, waited for as
    wait_serving does for SERVING_WAIT_SECONDS of the environment, and has held its start probe for start_probe_seconds.
    A turn that proves it replaced no worker pod leaves the earlier healthy time, so it starts no cool off, and the
    owner's hive record ends here. Before any deployment read, writes a sticky CHECKING_MARK so a reader sees an
    in-progress release rather than an unmarked lease; any failure before the lease frees, including a failed status
    read, rewrites that mark instead of clearing it, so a SyncFail abandon can never free a hive this never confirmed
    healthy. A start probe that finds a pod failed after its first reading rewrites it
    START_PROBE_FAILED_MARK, and every later release on that lease, such as the hook Job's retry, raises PROBE_FAILED on
    that without reading or writing, so only the master's clear frees it; a first reading with a pod not started or no
    current pod, or a refused API read, rewrites it 1, which a later release that passes may still free. Each write
    retries itself alone on a Conflict; when the outcome write exhausts its retries the original failure is raised and
    the lease keeps CHECKING_MARK, not the rewritten outcome. A later release that finds CHECKING_MARK raises
    OUTCOME_UNRECORDED and writes nothing while other_release_alive, else it checks the hive again."""
    path = lease_path(namespace, name)
    lease = owned_lease(api, path, owner)
    metadata: Json = lease.get("metadata") or {}
    annotations: Json = metadata.get("annotations") or {}
    marker = annotations.get(RELEASE_FAILED_ANNOTATION)
    if marker == START_PROBE_FAILED_MARK:
        raise ProbeFailed(PROBE_FAILED)
    if marker == CHECKING_MARK and other_release_alive(api, hive_namespace):
        raise ProbeFailed(OUTCOME_UNRECORDED)
    _mark_lease(api, path, owner, CHECKING_MARK)
    try:
        workloads = wait_serving(api, hive_namespace, deployment, float(os.environ.get(SERVING_WAIT_ENV, "0")))
        if start_probe_seconds > 0:
            start_probe(api, hive_namespace, workloads, start_probe_seconds)
    except Exception as failure:
        try:
            _mark_lease(api, path, owner, START_PROBE_FAILED_MARK if isinstance(failure, ProbeFailed) else "1")
        except Exception:
            pass
        raise failure

    @retry_conflicts
    def release_success() -> None:
        freed = owned_lease(api, path, owner)
        records = hive_records(freed, time.time())
        before = records.pop(owner, {}).get("workers")
        freed["spec"]["holderIdentity"] = ""
        annotations = freed["metadata"].setdefault("annotations", {})
        if not before or worker_reading(api, hive_namespace, deployment) != before:
            annotations[HEALTHY_ANNOTATION] = str(time.time())
        annotations.pop(RELEASE_FAILED_ANNOTATION, None)
        store_entries(freed, HIVES_ANNOTATION, records)
        api.request("PUT", path, freed)

    release_success()


@retry_conflicts
def clear(api: Kubernetes, namespace: str, name: str, owner: str) -> None:
    """Free a halted lease by hand, for the master's recovery command: refuses unless the lease is still held by
    owner and is either expired or marked release-failed, so a healthy or still-cooling rollout is never cleared
    by mistake; run only once the named owner is confirmed unhealthy."""
    path = lease_path(namespace, name)
    lease = api.request("GET", path)
    if lease is None:
        return
    spec = lease["spec"]
    metadata: Json = lease.get("metadata") or {}
    annotations: Json = metadata.get("annotations") or {}
    stuck = expired(spec, time.time()) or bool(annotations.get(RELEASE_FAILED_ANNOTATION))
    if spec.get("holderIdentity") != owner or not stuck:
        raise RuntimeError("lease is not a stuck owner's; refusing to clear")
    spec["holderIdentity"] = ""
    annotations.pop(RELEASE_FAILED_ANNOTATION, None)
    api.request("PUT", path, lease)


def ready(marker: Path, now: float) -> bool:
    return marker.is_file() and 0 <= now - marker.stat().st_mtime < 60


def apps_path(namespace: str, kind: str, name: str = "") -> str:
    """Name an apps/v1 collection in namespace, or one object of it when name is given."""
    path = f"/apis/apps/v1/namespaces/{quote(namespace, safe='')}/{kind}"
    return f"{path}/{quote(name, safe='')}" if name else path


def worker_path(namespace: str, worker: str) -> str:
    """Name the worker the hooks were given: statefulsets/NAME is a StatefulSet, any other name a Deployment."""
    name = worker.removeprefix(STATEFUL_SET)
    return apps_path(namespace, "deployments" if name == worker else "statefulsets", name)


def core_path(namespace: str, kind: str, name: str = "") -> str:
    """Name a core v1 collection in namespace, or one object of it when name is given."""
    path = f"/api/v1/namespaces/{quote(namespace, safe='')}/{kind}"
    return f"{path}/{quote(name, safe='')}" if name else path


def selected(deployment: Json) -> str:
    """Render the label selector query that lists the objects deployment selects."""
    labels: Json = deployment["spec"]["selector"]["matchLabels"]
    return "?labelSelector=" + quote(",".join(f"{key}={value}" for key, value in sorted(labels.items())), safe="")


def image_id(pod: Json, container: str) -> str:
    """Return the image digest the named container of pod runs, empty when unknown."""
    status: Json = pod.get("status") or {}
    statuses: list[Json] = status.get("containerStatuses") or []
    return next((item.get("imageID") or "" for item in statuses if item.get("name") == container), "")


def owned(item: Json, owner: str) -> bool:
    """Tell whether item is owned by the object whose uid is owner."""
    references: list[Json] = item["metadata"].get("ownerReferences") or []
    return any(reference.get("uid") == owner for reference in references)


def live_pod(pod: Json, owner: str) -> bool:
    """Tell whether pod is a ready, not terminating pod of the ReplicaSet whose uid is owner."""
    status: Json = pod.get("status") or {}
    conditions: list[Json] = status.get("conditions") or []
    return (
        not pod["metadata"].get("deletionTimestamp")
        and owned(pod, owner)
        and any(item.get("type") == "Ready" and item.get("status") == "True" for item in conditions)
    )


def revision_of(item: Json) -> str | None:
    """Return the Deployment revision a Deployment or ReplicaSet records, None when it records none."""
    annotations: Json = item["metadata"].get("annotations") or {}
    revision: str | None = annotations.get(REVISION_ANNOTATION)
    return revision


def current_replica_set(api: Kubernetes, namespace: str, deployment: Json) -> Json | None:
    """Return the one ReplicaSet of deployment at its current revision, None when there is not exactly one."""
    revision = revision_of(deployment)
    listed: Json = api.request("GET", apps_path(namespace, "replicasets") + selected(deployment)) or {}
    items: list[Json] = listed.get("items") or []
    matches = [item for item in items if owned(item, deployment["metadata"]["uid"]) and revision_of(item) == revision]
    return matches[0] if revision and len(matches) == 1 else None


def hive_containers(workload: Json) -> tuple[str, ...]:
    containers = workload.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    return ("worker-hive", "masters") if any(item.get("name") == "masters" for item in containers) else ("worker-hive",)


def runs_release(api: Kubernetes, namespace: str, deployment: Json, replica_set: Json, image: str) -> bool:
    """Tell whether every worker pod is a live pod of replica_set whose worker container runs image."""
    listed: Json = api.request("GET", core_path(namespace, "pods") + selected(deployment)) or {}
    pods: list[Json] = listed.get("items") or []
    uid = replica_set["metadata"]["uid"]
    return (
        bool(image)
        and len(pods) == deployment["spec"]["replicas"]
        and all(
            live_pod(pod, uid) and all(image_id(pod, name) == image for name in hive_containers(deployment))
            for pod in pods
        )
    )


def started(pod: Json, owner: str, expected: tuple[str, ...] = ()) -> bool:
    """Tell whether pod is a live pod of the ReplicaSet whose uid is owner, Running with every container ready."""
    status: Json = pod.get("status") or {}
    containers: list[Json] = status.get("containerStatuses") or []
    return (
        live_pod(pod, owner)
        and status.get("phase") == "Running"
        and bool(containers)
        and set(expected).issubset({item.get("name") for item in containers})
        and all(item.get("ready") is True for item in containers)
    )


def restarts(pod: Json) -> int:
    """Count every restart of pod's containers."""
    status: Json = pod.get("status") or {}
    containers: list[Json] = status.get("containerStatuses") or []
    return sum(int(item.get("restartCount", 0)) for item in containers)


def member_reading(api: Kubernetes, namespace: str, stateful_set: Json) -> dict[str, int]:
    """Read the restart count of every pod of stateful_set by pod name and uid, because a new pod takes the name of the
    one it replaces; raises unless all its replicas are started on its update revision."""
    listed: Json = api.request("GET", core_path(namespace, "pods") + selected(stateful_set)) or {}
    items: list[Json] = listed.get("items") or []
    uid, revision = stateful_set["metadata"]["uid"], stateful_set["status"]["updateRevision"]
    expected = ("worker-hive", "masters") if "masters" in hive_containers(stateful_set) else ()
    pods = [
        pod
        for pod in items
        if started(pod, uid, expected) and pod["metadata"]["labels"].get(REVISION_LABEL) == revision
    ]
    if len(pods) != stateful_set["spec"]["replicas"]:
        raise ProbeFailed(PROBE_FAILED)
    return {f"{pod['metadata']['name']}/{pod['metadata']['uid']}": restarts(pod) for pod in pods}


def probe_reading(api: Kubernetes, namespace: str, deployment: Json) -> dict[str, int]:
    """Read the restart count of every pod of deployment's current ReplicaSet by pod name; raises unless that
    ReplicaSet has pods and every one of them is started. A StatefulSet is read by member_reading."""
    if deployment.get("kind") == "StatefulSet":
        return member_reading(api, namespace, deployment)
    replica_set = current_replica_set(api, namespace, deployment)
    if replica_set is None:
        raise ProbeFailed(PROBE_FAILED)
    uid = replica_set["metadata"]["uid"]
    listed: Json = api.request("GET", core_path(namespace, "pods") + selected(deployment)) or {}
    items: list[Json] = listed.get("items") or []
    pods = [pod for pod in items if owned(pod, uid)]
    expected = ("worker-hive", "masters") if "masters" in hive_containers(deployment) else ()
    if not pods or not all(started(pod, uid, expected) for pod in pods):
        raise ProbeFailed(PROBE_FAILED)
    return {pod["metadata"]["name"]: restarts(pod) for pod in pods}


def worker_reading(api: Kubernetes, namespace: str, deployments: str) -> dict[str, int] | None:
    """Read the restart count of every worker pod of the named deployments by pod name, None when none is named, one
    is not started or one cannot be read."""
    reading: dict[str, int] = {}
    try:
        for name in filter(None, deployments.split(",")):
            deployment = api.request("GET", worker_path(namespace, name))
            if deployment is None:
                return None
            reading.update(probe_reading(api, namespace, deployment))
    except (RuntimeError, Conflict, OSError, KeyError):
        return None
    return reading or None


def start_probe(api: Kubernetes, namespace: str, deployments: list[Json], seconds: float) -> None:
    """Hold the start probe for seconds, reading the pods of every deployment's current ReplicaSet every
    PROBE_INTERVAL_SECONDS and once more at the end; raises ProbeFailed once any pod is no longer started, is replaced
    or has restarted, and a plain RuntimeError when the first reading already finds one not started or no current pod."""
    try:
        first = [probe_reading(api, namespace, item) for item in deployments]
    except ProbeFailed as unready:
        raise RuntimeError(PROBE_FAILED) from unready
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        time.sleep(min(PROBE_INTERVAL_SECONDS, left))
        if [probe_reading(api, namespace, item) for item in deployments] != first:
            raise ProbeFailed(PROBE_FAILED)


def stale_stamp(deployment: Json, release: str) -> bool:
    """Tell whether deployment's pod template carries a release stamp other than release."""
    annotations: Json = deployment["spec"]["template"]["metadata"].get("annotations") or {}
    return RELEASE_ANNOTATION in annotations and annotations[RELEASE_ANNOTATION] != release


def update(api: Kubernetes, path: str, change: Callable[[Json], None]) -> None:
    """Read the object at path, apply change and write it back, rereading after a write another writer raced."""
    for _ in range(WRITE_ATTEMPTS):
        item = api.request("GET", path)
        if item is None:
            raise RuntimeError(f"{path} is gone")
        change(item)
        try:
            api.request("PUT", path, item)
            return
        except Conflict:
            continue
    raise Conflict()


def pause_for_restamp(release: str) -> Callable[[Json], None]:
    """Pause a Deployment so a template change creates no ReplicaSet, marking the pause with the release it stamps."""

    def change(deployment: Json) -> None:
        deployment["spec"]["paused"] = True
        deployment["metadata"].setdefault("annotations", {})[RESTAMP_PAUSED_ANNOTATION] = release

    return change


def release_stamped(release: str) -> Callable[[Json], None]:
    """Write release into the pod template stamp of a Deployment or ReplicaSet."""

    def change(item: Json) -> None:
        item["spec"]["template"]["metadata"].setdefault("annotations", {})[RELEASE_ANNOTATION] = release

    return change


def resumed_from_restamp(release: str) -> Callable[[Json], None]:
    """Unpause a Deployment the restamp paused and drop its marker, stamping release into its pod template in the
    same write when release is given."""

    def change(deployment: Json) -> None:
        deployment["spec"]["paused"] = False
        annotations: Json = deployment["metadata"].get("annotations") or {}
        annotations.pop(RESTAMP_PAUSED_ANNOTATION, None)
        if release:
            release_stamped(release)(deployment)

    return change


def settled(api: Kubernetes, path: str, attempts: int) -> None:
    """Wait, reading once a second for at most attempts reads, until the Deployment controller has observed the
    Deployment's latest generation."""
    for _ in range(attempts):
        deployment = api.request("GET", path)
        if (
            deployment is not None
            and deployment["status"].get("observedGeneration", 0) >= deployment["metadata"]["generation"]
        ):
            return
        time.sleep(1)
    raise TimeoutError("the worker deployment never observed its pause")


def restamp(
    api: Kubernetes, namespace: str, name: str, release: str, image: str, settle: int = SETTLE_ATTEMPTS
) -> bool:
    """Write release into a serving worker's pod template stamp without recreating it, when every worker pod is a
    live pod of its current ReplicaSet running image, the digest of the hook's own release image. Pauses the
    Deployment, stamps the ReplicaSet, then stamps and unpauses the Deployment, so the controller adopts the existing
    ReplicaSet. Any other worker, or a failure before the pause, gets no write and rolls as before; a failure after
    the pause still unpauses with the stamp, so the worker rolls as before. When that unpause itself cannot be
    written the error is raised, failing the sync so the SyncFail hook unpauses the marked Deployment. Returns True
    only when the worker is kept.
    """
    path = apps_path(namespace, "deployments", name)
    try:
        deployment = api.request("GET", path)
        if deployment is None:
            print(f"hive worker {name} not kept: deployment is missing")
            return False
        if deployment["spec"].get("paused"):
            print(f"hive worker {name} not kept: deployment is paused")
            return False
        if not serving(deployment):
            print(f"hive worker {name} not kept: deployment is not serving")
            return False
        if not stale_stamp(deployment, release):
            print(f"hive worker {name} not kept: release stamp is missing or already current")
            return False
        replica_set = current_replica_set(api, namespace, deployment)
        if replica_set is None:
            print(f"hive worker {name} not kept: current ReplicaSet is unknown")
            return False
        if not runs_release(api, namespace, deployment, replica_set, image):
            reason = "worker pods do not all prove the release image" if image else "hook release image is unknown"
            print(f"hive worker {name} not kept: {reason}")
            return False
    except (RuntimeError, Conflict, OSError, KeyError):
        print(f"hive worker {name} not kept: worker state could not be read")
        return False
    try:
        update(api, path, pause_for_restamp(release))
    except Conflict:
        print(f"hive worker {name} not kept: deployment pause conflicted")
        return False
    except (RuntimeError, OSError):
        unpause_restamped(api, namespace, name)
        print(f"hive worker {name} not kept: deployment could not be paused")
        return False
    kept = True
    try:
        settled(api, path, settle)
        update(api, apps_path(namespace, "replicasets", replica_set["metadata"]["name"]), release_stamped(release))
    except (RuntimeError, Conflict, OSError, TimeoutError, KeyError):
        print(f"hive worker {name} not kept: paused worker could not be restamped")
        kept = False
    update(api, path, resumed_from_restamp(release))
    return kept


def unpause_restamped(api: Kubernetes, namespace: str, deployments: str) -> None:
    """Unpause each named worker Deployment the restamp paused and could not unpause, stamping the release its pause
    marker names, and leave a Deployment paused by anyone else as it is; the SyncFail hook runs this so a failed sync
    never leaves a hive paused. Every name is tried before the first failure is raised."""
    failures: list[Exception] = []
    for name in filter(None, deployments.split(",")):
        if name.startswith(STATEFUL_SET):
            continue
        path = apps_path(namespace, "deployments", name)
        try:
            deployment = api.request("GET", path)
            annotations: Json = (deployment or {}).get("metadata", {}).get("annotations") or {}
            if RESTAMP_PAUSED_ANNOTATION in annotations:
                update(api, path, resumed_from_restamp(annotations[RESTAMP_PAUSED_ANNOTATION]))
        except (RuntimeError, Conflict, OSError, KeyError) as failure:
            failures.append(failure)
    if failures:
        raise failures[0]


def own_image(api: Kubernetes, namespace: str, attempts: int = OWN_IMAGE_ATTEMPTS) -> str:
    """Return the image digest the hook's own rollout container runs, reading its pod, named by POD_NAME, once a
    second for at most attempts reads until the kubelet posts that digest, which a loaded node does only some time
    after the container starts; empty when POD_NAME is unset, the pod cannot be read or the digest never appears."""
    pod_name = os.environ.get("POD_NAME")
    if not pod_name:
        return ""
    for attempt in range(attempts):
        if attempt:
            time.sleep(1)
        try:
            image = image_id(api.request("GET", core_path(namespace, "pods", pod_name)) or {}, "rollout")
        except (RuntimeError, OSError):
            return ""
        if image:
            return image
    return ""


def keep(api: Kubernetes, namespace: str, deployments: str, release: str) -> None:
    """Restamp each named worker hive already running the hook's own release image instead of letting the sync
    recreate it."""
    image = own_image(api, namespace)
    for name in filter(None, deployments.split(",")):
        if name.startswith(STATEFUL_SET):
            print(f"hive worker {name} not kept: a StatefulSet restarts its pods for every release")
        elif restamp(api, namespace, name, release, image):
            print(f"hive worker {name} already runs release {release}; kept without a restart")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["acquire", "release", "abandon", "ready", "clear"])
    parser.add_argument("--namespace", default="default")
    parser.add_argument("--name", default="agentihooks-hive-rollout")
    parser.add_argument("--owner", default="")
    parser.add_argument("--hive-namespace", default="")
    parser.add_argument("--deployment", default="")
    parser.add_argument("--cool-off-seconds", type=int, default=DEFAULT_COOL_OFF_SECONDS)
    parser.add_argument("--start-probe-seconds", type=int, default=DEFAULT_START_PROBE_SECONDS)
    parser.add_argument("--lease-seconds", type=int, default=LEASE_SECONDS)
    parser.add_argument("--release")
    parser.add_argument("--sync-window-schedule")
    parser.add_argument("--sync-window-seconds", type=int, default=0)
    parser.add_argument("--sync-window-time-zone", default="UTC")
    parser.add_argument("--rollout-seconds", type=int, default=0)
    args = parser.parse_args()
    if args.sync_window_schedule and (
        args.sync_window_seconds <= 0
        or args.rollout_seconds <= 0
        or not readable_window(args.sync_window_schedule, args.sync_window_time_zone)
    ):
        parser.error(
            "--sync-window-schedule needs a five field cron schedule, a known --sync-window-time-zone and a positive "
            "--sync-window-seconds and --rollout-seconds"
        )
    if args.action == "ready":
        raise SystemExit(0 if ready(Path(os.environ["HIVE_READY_FILE"]), time.time()) else 1)
    api = (
        Kubernetes(local=True)
        if args.action == "clear" and not os.environ.get("KUBERNETES_SERVICE_HOST")
        else Kubernetes()
    )
    if args.action == "acquire":
        try:
            acquire(
                api,
                args.namespace,
                args.name,
                args.owner,
                cool_off_seconds=args.cool_off_seconds,
                hive=Hive(
                    args.hive_namespace,
                    SyncWindow(
                        args.sync_window_schedule,
                        args.sync_window_seconds,
                        args.sync_window_time_zone,
                        args.rollout_seconds,
                    )
                    if args.sync_window_schedule
                    else None,
                    args.deployment,
                    args.lease_seconds,
                ),
            )
        except WindowClosed as closed:
            print(f"WindowClosed: {closed}")
            raise SystemExit(WINDOW_CLOSED_EXIT) from closed
        if args.release:
            keep(api, args.hive_namespace, args.deployment, args.release)
    elif args.action == "abandon":
        try:
            unpause_restamped(api, args.hive_namespace, args.deployment)
        finally:
            hive = Hive(args.hive_namespace, workers=args.deployment)
            abandon(api, args.namespace, args.name, args.owner, hive)
    elif args.action == "clear":
        clear(api, args.namespace, args.name, args.owner)
    else:
        try:
            release(
                api,
                args.namespace,
                args.name,
                args.owner,
                args.hive_namespace,
                args.deployment,
                start_probe_seconds=args.start_probe_seconds,
            )
        except NeverServed as unserved:
            print(f"NeverServed: {unserved}")
            raise SystemExit(NEVER_SERVED_EXIT) from unserved


if __name__ == "__main__":
    main()
