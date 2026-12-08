import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "deploy/helm/agentihooks-swarm"


def api_documents(chart: Path, replicas: int, *extra: str) -> dict[str, dict]:
    result = subprocess.run(
        [
            "helm",
            "template",
            "agentihooks-swarm",
            str(chart),
            "--set",
            "api.enabled=true",
            "--set",
            "ledger.env.AGENTIHOOKS_SWARM_DATABASE_URL=postgresql://ledger@db/ledger",
            "--set",
            f"api.replicas={replicas}",
            *extra,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return {
        document["kind"]: document
        for document in yaml.safe_load_all(result.stdout)
        if document and document.get("metadata", {}).get("name") == "agentihooks-swarm-api"
    }


@pytest.mark.feature("api-single-replica-rollout")
@pytest.mark.parametrize("replicas", [1, 2, 3])
def test_api_rollout_uses_no_surge_only_for_one_replica(replicas: int) -> None:
    spec = api_documents(CHART, replicas)["Deployment"]["spec"]
    assert spec["replicas"] == replicas
    if replicas == 1:
        assert spec["strategy"] == {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}}
        assert type(spec["strategy"]["rollingUpdate"]["maxSurge"]) is int
        assert type(spec["strategy"]["rollingUpdate"]["maxUnavailable"]) is int
    else:
        assert "strategy" not in spec


@pytest.mark.feature("api-single-replica-rollout")
@pytest.mark.parametrize("replicas", [1, 2])
def test_api_rollout_keeps_probes_scheduling_resources_and_budget(replicas: int) -> None:
    docs = api_documents(
        CHART,
        replicas,
        "--set",
        "ledger.tls.secretName=ledger-tls",
        "--set",
        "api.podDisruptionBudget.enabled=true",
        "--set",
        "api.affinity.nodeAffinity.requiredDuringSchedulingIgnoredDuringExecution.nodeSelectorTerms[0].matchExpressions[0].key=kubernetes.io/hostname",
        "--set",
        "api.affinity.nodeAffinity.requiredDuringSchedulingIgnoredDuringExecution.nodeSelectorTerms[0].matchExpressions[0].operator=In",
        "--set",
        "api.affinity.nodeAffinity.requiredDuringSchedulingIgnoredDuringExecution.nodeSelectorTerms[0].matchExpressions[0].values[0]=pinned",
        "--set",
        "api.resources.requests.memory=736Mi",
    )
    spec = docs["Deployment"]["spec"]
    pod = spec["template"]["spec"]
    container = pod["containers"][0]
    assert pod["terminationGracePeriodSeconds"] == 20
    expression = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"][
        0
    ]["matchExpressions"][0]
    assert expression == {"key": "kubernetes.io/hostname", "operator": "In", "values": ["pinned"]}
    assert container["resources"]["requests"]["memory"] == "736Mi"
    for name in ("readinessProbe", "livenessProbe"):
        assert container[name]["httpGet"]["scheme"] == "HTTPS"
        assert container[name]["httpGet"]["path"] == "/healthz"
    assert spec["selector"]["matchLabels"].items() <= spec["template"]["metadata"]["labels"].items()
    assert ("PodDisruptionBudget" in docs) == (replicas > 1)
    if replicas > 1:
        assert docs["PodDisruptionBudget"]["spec"] == {"maxUnavailable": 1, "selector": spec["selector"]}
