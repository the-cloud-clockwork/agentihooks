import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "deploy/helm/agentihooks-swarm"


def api_documents(chart: Path, replicas: int | None, *extra: str) -> dict[str, dict]:
    count = [] if replicas is None else ["--set", f"api.replicas={replicas}"]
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
            *count,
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
def test_api_rollout_uses_no_surge_for_every_replica_count(replicas: int) -> None:
    spec = api_documents(CHART, replicas)["Deployment"]["spec"]
    assert spec["replicas"] == replicas
    assert spec["strategy"] == {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}}
    assert type(spec["strategy"]["rollingUpdate"]["maxSurge"]) is int
    assert type(spec["strategy"]["rollingUpdate"]["maxUnavailable"]) is int


@pytest.mark.feature("api-single-replica-rollout")
def test_api_default_runs_two_pods_and_keeps_one_serving_through_a_rollout_and_a_drain() -> None:
    docs = api_documents(CHART, None)
    spec = docs["Deployment"]["spec"]
    rolling = spec["strategy"]["rollingUpdate"]
    budget = docs["PodDisruptionBudget"]["spec"]
    assert spec["replicas"] == 2
    assert rolling == {"maxSurge": 0, "maxUnavailable": 1}
    assert spec["replicas"] + rolling["maxSurge"] == 2
    assert spec["replicas"] - rolling["maxUnavailable"] >= 1
    assert budget == {"maxUnavailable": 1, "selector": spec["selector"]}
    assert spec["replicas"] - budget["maxUnavailable"] >= 1


@pytest.mark.feature("api-single-replica-rollout")
@pytest.mark.parametrize("replicas", [1, 2])
def test_api_rollout_opts_in_to_surge_before_draining(replicas: int) -> None:
    surge = ["--set", "api.rollout.maxSurge=1", "--set", "api.rollout.maxUnavailable=0"]
    spec = api_documents(CHART, replicas, *surge)["Deployment"]["spec"]
    assert spec["strategy"] == {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0}}
    assert type(spec["strategy"]["rollingUpdate"]["maxSurge"]) is int
    assert type(spec["strategy"]["rollingUpdate"]["maxUnavailable"]) is int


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
@pytest.mark.parametrize("plant", ["gated", "surge", "unavailable", "swapped", "removed"])
def test_api_rollout_template_faults_are_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plant: str) -> None:
    chart = tmp_path / "chart"
    shutil.copytree(CHART, chart, copy_function=shutil.copyfile)
    template = chart / "templates/api.yaml"
    source = template.read_text()
    surge = "{{ int .Values.api.rollout.maxSurge }}"
    unavailable = "{{ int .Values.api.rollout.maxUnavailable }}"
    block = f"""  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: {surge}
      maxUnavailable: {unavailable}
"""
    assert source.count(block) == 1
    changes = {
        "gated": "  {{- if eq $replicas 1 }}\n" + block + "  {{- end }}\n",
        "surge": block.replace(surge, "1"),
        "unavailable": block.replace(unavailable, "0"),
        "swapped": block.replace(surge, "SURGE").replace(unavailable, surge).replace("SURGE", unavailable),
        "removed": "",
    }
    template.write_text(source.replace(block, changes[plant]))
    monkeypatch.setitem(globals(), "CHART", chart)
    with pytest.raises((AssertionError, KeyError)):
        for replicas in (1, 2, 3):
            test_api_rollout_uses_no_surge_for_every_replica_count(replicas)
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "chart_api.py"), str(chart)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "rollout strategy" in result.stderr
