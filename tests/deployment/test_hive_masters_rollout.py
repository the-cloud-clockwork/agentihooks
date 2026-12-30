from copy import deepcopy
from typing import Any, cast

import pytest

from scripts.hive import rollout

pytestmark = pytest.mark.feature("hive-masters-chart")


def workload(kind: str) -> dict[str, Any]:
    return {
        "kind": kind,
        "metadata": {
            "uid": "workload",
            "annotations": {"deployment.kubernetes.io/revision": "2"},
        },
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": "hive"}},
            "template": {"spec": {"containers": [{"name": "worker-hive"}, {"name": "masters"}]}},
        },
        "status": {"updateRevision": "new"},
    }


def hive_pod(kind: str) -> dict[str, Any]:
    return {
        "metadata": {
            "name": "hive-0",
            "uid": "pod-uid",
            "ownerReferences": [{"uid": "workload" if kind == "StatefulSet" else "replica"}],
            "labels": {"controller-revision-hash": "new"},
        },
        "status": {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True"}],
            "containerStatuses": [
                {"name": name, "ready": True, "restartCount": 0, "imageID": "sha256:release"}
                for name in ("worker-hive", "masters")
            ],
        },
    }


class Cluster:
    def __init__(self, kind: str) -> None:
        self.workload = workload(kind)
        self.pod = hive_pod(kind)

    def request(self, method: str, path: str, body: Any = None) -> Any:
        assert method == "GET"
        if "/pods?" in path:
            return {"items": [deepcopy(self.pod)]}
        if "/replicasets?" in path:
            return {
                "items": [
                    {
                        "metadata": {
                            "uid": "replica",
                            "ownerReferences": [{"uid": "workload"}],
                            "annotations": {"deployment.kubernetes.io/revision": "2"},
                        }
                    }
                ]
            }
        return deepcopy(self.workload)


@pytest.mark.parametrize("kind", ["Deployment", "StatefulSet"])
@pytest.mark.parametrize("masters", ["ready", "unready", "missing"])
@pytest.mark.feature("hive-masters-chart")
def test_worker_reading_requires_both_declared_containers(kind: str, masters: str) -> None:
    cluster = Cluster(kind)
    if masters == "missing":
        cluster.pod["status"]["containerStatuses"].pop()
    elif masters == "unready":
        cluster.pod["status"]["containerStatuses"][1]["ready"] = False
    name = "statefulsets/hive" if kind == "StatefulSet" else "hive"
    reading = rollout.worker_reading(cast(rollout.Kubernetes, cluster), "hive", name)
    assert (reading is not None) == (masters == "ready")


@pytest.mark.parametrize("masters", ["release", "old", "unknown", "missing"])
@pytest.mark.feature("hive-masters-chart")
def test_release_stamp_requires_both_container_images(masters: str) -> None:
    cluster = Cluster("Deployment")
    if masters == "missing":
        cluster.pod["status"]["containerStatuses"].pop()
    else:
        cluster.pod["status"]["containerStatuses"][1]["imageID"] = {
            "release": "sha256:release",
            "old": "sha256:old",
            "unknown": "",
        }[masters]
    assert rollout.runs_release(
        cast(rollout.Kubernetes, cluster),
        "hive",
        cluster.workload,
        {"metadata": {"uid": "replica"}},
        "sha256:release",
    ) == (masters == "release")


def test_masters_restart_changes_the_worker_reading() -> None:
    cluster = Cluster("Deployment")
    before = rollout.worker_reading(cast(rollout.Kubernetes, cluster), "hive", "hive")
    cluster.pod["status"]["containerStatuses"][1]["restartCount"] = 1
    after = rollout.worker_reading(cast(rollout.Kubernetes, cluster), "hive", "hive")
    assert before == {"hive-0": 0}
    assert after == {"hive-0": 1}
