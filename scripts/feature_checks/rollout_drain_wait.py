"""Live check that a hive release started while the old worker still drains waits for the new one, asked of the
installed gate over one lease and one worker held in memory."""

import copy
import os
from contextlib import suppress
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

OWNER = "probe"
DRAINING_READS = 3


class _Cluster:
    """A cluster whose worker serves only after it was read draining times."""

    def __init__(self, draining: float) -> None:
        self.lease: dict[str, Any] = {"metadata": {}, "spec": {"holderIdentity": OWNER}}
        self.draining = draining
        self.freed = 0

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if "/leases/" in path:
            if body is not None:
                self.lease = copy.deepcopy(body)
                self.freed += not body["spec"]["holderIdentity"]
            return copy.deepcopy(self.lease)
        serves = int(self.draining <= 0)
        self.draining -= 1
        counts = dict.fromkeys(("updatedReplicas", "readyReplicas", "availableReplicas"), serves)
        return {
            "metadata": {"generation": 1},
            "spec": {"replicas": 1},
            "status": {"observedGeneration": 1, **counts},
        }


def waited_out() -> bool:
    """Whether a release started in the drain frees the lease once, when the new worker serves, and one whose worker
    never serves keeps the lease with a mark."""
    from scripts.hive import rollout

    def run(draining: float, seconds: float) -> _Cluster:
        cluster = _Cluster(draining)
        api = cast(Any, SimpleNamespace(request=cluster.request))
        with patch.dict(os.environ, {rollout.SERVING_WAIT_ENV: str(seconds)}), suppress(rollout.NeverServed):
            rollout.release(api, "probe", "lease", OWNER, "probe", "worker")
        return cluster

    with patch.object(rollout, "PROBE_INTERVAL_SECONDS", 0.01):
        drained, lost = run(DRAINING_READS, 30), run(float("inf"), 0.05)
    marks: dict[str, Any] = lost.lease["metadata"].get("annotations", {})
    return drained.freed == 1 and lost.freed == 0 and marks.get(rollout.RELEASE_FAILED_ANNOTATION) == "1"
