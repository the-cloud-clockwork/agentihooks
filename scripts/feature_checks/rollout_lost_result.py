"""Live check that a hive release frees the lease an earlier release left without a result, asked of the installed gate
over one lease, one worker and the pods of one release Job held in memory."""

import copy
import os
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

OWNER = "probe"


class _Cluster:
    """A cluster that answers the gate with a serving worker and refuses every request once its writes are used up."""

    def __init__(self) -> None:
        self.lease: dict[str, Any] = {"metadata": {}, "spec": {"holderIdentity": OWNER}}
        self.writes = 1
        self.sibling = "Running"

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.writes:
            raise RuntimeError("the account of this release is gone")
        if "/leases/" in path:
            if body is not None:
                self.writes -= 1
                self.lease = copy.deepcopy(body)
            return copy.deepcopy(self.lease)
        if "/pods" in path:
            own, sibling = self._pod("own", "Running"), self._pod("sibling", self.sibling)
            return own if path.endswith("/own") else {"items": [own, sibling]}
        counts = dict.fromkeys(("observedGeneration", "updatedReplicas", "readyReplicas", "availableReplicas"), 1)
        return {"metadata": {"generation": 1}, "spec": {"replicas": 1}, "status": counts}

    @staticmethod
    def _pod(name: str, phase: str) -> dict[str, Any]:
        labels = {"batch.kubernetes.io/job-name": "release"}
        return {"metadata": {"name": name, "labels": labels}, "status": {"phase": phase}}


def healed() -> bool:
    """Whether a release that lost its rights after its first write keeps the lease, a later one writes nothing while
    another of its Job runs and frees the lease once that one ended, and a failed start probe still keeps it."""
    from scripts.hive import rollout

    cluster = _Cluster()
    api = cast(Any, SimpleNamespace(request=cluster.request))

    def freed(writes: int, sibling: str) -> bool:
        cluster.writes, cluster.sibling = writes, sibling
        try:
            rollout.release(api, "probe", "lease", OWNER, "probe", "worker")
        except RuntimeError:
            return False
        return not cluster.lease["spec"]["holderIdentity"]

    with patch.dict(os.environ, {"POD_NAME": "own"}):
        lost = not freed(1, "Failed")
        marked = copy.deepcopy(cluster.lease)
        beside = not freed(9, "Running") and cluster.lease == marked
        alone = freed(9, "Failed")
        marked["metadata"]["annotations"][rollout.RELEASE_FAILED_ANNOTATION] = "start-probe"
        cluster.lease = marked
        return lost and beside and alone and not freed(9, "Failed")
