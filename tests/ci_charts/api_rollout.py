import shutil
import subprocess
import sys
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
def test_api_rollout_surges_before_draining_only_for_one_replica(replicas: int) -> None:
    spec = api_documents(CHART, replicas)["Deployment"]["spec"]
    assert spec["replicas"] == replicas
    if replicas == 1:
        assert spec["strategy"] == {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0}}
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


@pytest.mark.feature("api-single-replica-rollout")
@pytest.mark.parametrize("plant", ["ungated", "surge", "unavailable", "inverted", "removed"])
def test_api_rollout_template_faults_are_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plant: str) -> None:
    chart = tmp_path / "chart"
    shutil.copytree(CHART, chart, copy_function=shutil.copyfile)
    template = chart / "templates/api.yaml"
    source = template.read_text()
    block = """  {{- if eq $replicas 1 }}
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 1
      maxUnavailable: 0
  {{- end }}
"""
    assert source.count(block) == 1
    changes = {
        "ungated": block.replace("  {{- if eq $replicas 1 }}\n", "").replace("  {{- end }}\n", ""),
        "surge": block.replace("maxSurge: 1", "maxSurge: 0"),
        "unavailable": block.replace("maxUnavailable: 0", "maxUnavailable: 1"),
        "inverted": block.replace("if eq", "if ne"),
        "removed": "",
    }
    template.write_text(source.replace(block, changes[plant]))
    monkeypatch.setitem(globals(), "CHART", chart)
    with pytest.raises((AssertionError, KeyError)):
        for replicas in (1, 2, 3):
            test_api_rollout_surges_before_draining_only_for_one_replica(replicas)
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "chart_api.py"), str(chart)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "singleton strategy" in result.stderr or "multiple replica strategy" in result.stderr
