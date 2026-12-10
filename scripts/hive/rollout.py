import argparse
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

Json = dict[str, Any]
LEASE_SECONDS = 3600
ACQUIRE_SECONDS = LEASE_SECONDS + 1800


DEFAULT_COOL_OFF_SECONDS = 1800
HEALTHY_ANNOTATION = "agentihooks.io/healthy-at"
RELEASE_FAILED_ANNOTATION = "agentihooks.io/release-failed"


class Conflict(Exception):
    pass


class Halted(Exception):
    """A hive's rollout lease sat past its lease limit with no confirmed healthy release; the rollout stops here."""


class Kubernetes:
    def __init__(self):
        from scripts.swarm_v2.kubernetes.client import KubeHttp

        self.api = KubeHttp.in_cluster(os.environ)

    def request(self, method: str, path: str, body: Json | None = None) -> Json | None:
        status, result = self.api.send(method, path, body)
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


def acquire(
    api: Kubernetes,
    namespace: str,
    name: str,
    owner: str,
    timeout: int = ACQUIRE_SECONDS,
    cool_off_seconds: int = DEFAULT_COOL_OFF_SECONDS,
    hive_namespace: str = "",
) -> None:
    """Take the rollout lease for owner, waiting for a free, cooled-off lease until timeout.

    A lease still held past its lease limit with no confirmed-healthy release raises Halted instead of
    being handed to owner: the previous hive was never proven healthy, so the rollout stops here. A
    Halted lease also raises a Warning Event in hive_namespace, when given, for the swarm master to see."""
    path = lease_path(namespace, name)
    deadline = time.monotonic() + timeout
    while True:
        lease = api.request("GET", path)
        if lease is not None and lease["spec"].get("holderIdentity") == owner:
            return
        now = time.time()
        if lease is None or not lease["spec"].get("holderIdentity"):
            healthy = healthy_at(lease)
            if healthy is None or now - healthy >= cool_off_seconds:
                wanted = lease or {
                    "apiVersion": "coordination.k8s.io/v1",
                    "kind": "Lease",
                    "metadata": {"name": name, "namespace": namespace},
                    "spec": {},
                }
                wanted["spec"].update(
                    holderIdentity=owner, leaseDurationSeconds=LEASE_SECONDS, renewTime=micro_time(now)
                )
                try:
                    api.request("PUT" if lease else "POST", path if lease else path.rsplit("/", 1)[0], wanted)
                    return
                except Conflict:
                    pass
        elif expired(lease["spec"], now):
            holder = lease["spec"]["holderIdentity"]
            message = (
                f"hive rollout lease is still held by {holder} past its {LEASE_SECONDS}s lease limit with no "
                "confirmed healthy release; halting the rollout for every later hive"
            )
            if hive_namespace:
                alert(api, hive_namespace, owner, message)
            raise Halted(message)
        if time.monotonic() >= deadline:
            raise TimeoutError("another hive rollout owns the lease; no workload was changed")
        time.sleep(5)


def abandon(api: Kubernetes, namespace: str, name: str, owner: str) -> None:
    """Free the rollout lease after a sync failed before any release attempt; a failed release check keeps the
    lease held instead, so the master's recovery command is the only way to free it."""
    path = lease_path(namespace, name)
    lease = api.request("GET", path)
    if lease is None or lease["spec"].get("holderIdentity") != owner:
        return
    metadata: Json = lease.get("metadata") or {}
    annotations: Json = metadata.get("annotations") or {}
    if annotations.get(RELEASE_FAILED_ANNOTATION):
        return
    lease["spec"]["holderIdentity"] = ""
    annotations.pop(HEALTHY_ANNOTATION, None)
    api.request("PUT", path, lease)


def release(api: Kubernetes, namespace: str, name: str, owner: str, hive_namespace: str, deployment: str) -> None:
    """Free the rollout lease and record it confirmed-healthy, once every named deployment is serving; any
    failure before that, including a failed status read, marks the lease release-failed and keeps ownership
    instead of freeing it, so a SyncFail abandon can never free a hive this never confirmed healthy."""
    path = lease_path(namespace, name)
    lease = api.request("GET", path)
    if lease is None or lease["spec"].get("holderIdentity") != owner:
        raise RuntimeError("only the rollout owner can release the lease")
    try:
        for worker in deployment.split(","):
            workload = api.request(
                "GET",
                f"/apis/apps/v1/namespaces/{quote(hive_namespace, safe='')}/deployments/{quote(worker, safe='')}",
            )
            if workload is None or not serving(workload):
                raise RuntimeError("replacement hive is not serving; rollout ownership retained")
    except Exception as failure:
        try:
            lease["metadata"].setdefault("annotations", {})[RELEASE_FAILED_ANNOTATION] = "1"
            api.request("PUT", path, lease)
        except Exception:
            pass
        raise failure
    lease["spec"]["holderIdentity"] = ""
    annotations = lease["metadata"].setdefault("annotations", {})
    annotations[HEALTHY_ANNOTATION] = str(time.time())
    annotations.pop(RELEASE_FAILED_ANNOTATION, None)
    api.request("PUT", path, lease)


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


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["acquire", "release", "abandon", "ready", "clear"])
    parser.add_argument("--namespace", default="default")
    parser.add_argument("--name", default="agentihooks-hive-rollout")
    parser.add_argument("--owner", default="")
    parser.add_argument("--hive-namespace", default="")
    parser.add_argument("--deployment", default="")
    parser.add_argument("--cool-off-seconds", type=int, default=DEFAULT_COOL_OFF_SECONDS)
    args = parser.parse_args()
    if args.action == "ready":
        raise SystemExit(0 if ready(Path(os.environ["HIVE_READY_FILE"]), time.time()) else 1)
    api = Kubernetes()
    if args.action == "acquire":
        acquire(
            api,
            args.namespace,
            args.name,
            args.owner,
            cool_off_seconds=args.cool_off_seconds,
            hive_namespace=args.hive_namespace,
        )
    elif args.action == "abandon":
        abandon(api, args.namespace, args.name, args.owner)
    elif args.action == "clear":
        clear(api, args.namespace, args.name, args.owner)
    else:
        release(api, args.namespace, args.name, args.owner, args.hive_namespace, args.deployment)


if __name__ == "__main__":
    main()
