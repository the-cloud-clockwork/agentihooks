"""Live check that the rollout gate waits for both pods of a two pod hive and holds its lease long enough for both, asked
of the installed gate over one lease and one StatefulSet held in memory."""

import copy
from types import SimpleNamespace
from typing import Any, cast

WORKER = "statefulsets/worker"
LEASE_SECONDS = 5400
POD_SECONDS = 1200 + 30 + 600


class _Cluster:
    """A cluster that answers the gate with one lease and a two pod hive whose pods run the given revisions."""

    def __init__(self) -> None:
        self.lease: dict[str, Any] | None = None
        self.revisions = ("old", "old")

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if "/leases" in path:
            if body is not None:
                self.lease = copy.deepcopy(body)
            return copy.deepcopy(self.lease)
        if "/pods" in path:
            return {"items": [self._pod(index, revision) for index, revision in enumerate(self.revisions)]}
        counts = dict.fromkeys(("updatedReplicas", "readyReplicas", "availableReplicas"), 2)
        return {
            "kind": "StatefulSet",
            "metadata": {"uid": "hive", "generation": 1},
            "spec": {"replicas": 2, "selector": {"matchLabels": {"app": "probe"}}},
            "status": {"observedGeneration": 1, "updateRevision": "new", **counts},
        }

    @staticmethod
    def _pod(index: int, revision: str) -> dict[str, Any]:
        return {
            "metadata": {
                "name": f"worker-{index}",
                "uid": f"{revision}-{index}",
                "ownerReferences": [{"uid": "hive"}],
                "labels": {"controller-revision-hash": revision},
            },
            "status": {
                "phase": "Running",
                "conditions": [{"type": "Ready", "status": "True"}],
                "containerStatuses": [{"ready": True}],
            },
        }


def waits_for_both() -> bool:
    """Whether the lease of a two pod hive outlasts both pods in turn, stays held while pod 0 runs the old release and
    is freed once both run the new one."""
    from scripts.hive import rollout

    cluster = _Cluster()
    api = cast(Any, SimpleNamespace(request=cluster.request))
    hive = rollout.Hive("probe", workers=WORKER, lease_seconds=LEASE_SECONDS)
    rollout.acquire(api, "probe", "lease", "probe", timeout=0, hive=hive)
    held = (cluster.lease or {})["spec"]["leaseDurationSeconds"]

    def freed(*revisions: str) -> bool:
        cluster.revisions = cast(Any, revisions)
        try:
            rollout.release(api, "probe", "lease", "probe", "probe", WORKER, 0.01)
        except RuntimeError:
            return False
        return not (cluster.lease or {})["spec"]["holderIdentity"]

    return held > 2 * POD_SECONDS and not freed("old", "new") and freed("new", "new")
