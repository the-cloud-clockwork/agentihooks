from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "deploy/helm/agentihooks-swarm"
BASELINE = ROOT / "tests/deployment/fixtures/hive-herdr-off/worker-hive.yaml"
pytestmark = [pytest.mark.unit, pytest.mark.feature("hive-herdr-pod")]


@pytest.fixture(autouse=True)
def isolated_helm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    helm = shutil.which("helm")
    assert helm is not None, "helm is required to prove the rendered chart"
    tools = tmp_path / "tools"
    tools.mkdir()
    shutil.copy2(helm, tools / "helm")
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")


def values(members: int = 2, enabled: bool = True) -> dict[str, Any]:
    return {
        "hiveOnly": True,
        "workers": {
            "replicas": 1,
            "members": members,
            "maxAgents": 2,
            "credentialSecret": {"name": "worker-member", "key": "credential"},
            "envFromSecrets": ["account-settings"],
            "rollout": {"enabled": True},
            "ssh": {"enabled": True, "port": 2222},
            "herdr": {
                "enabled": enabled,
                "hiveCode": "hive-p7q9",
                "service": {"type": "LoadBalancer", "loadBalancerSourceRanges": ["192.0.2.0/24"]},
                "serverSecret": {"name": "herdr-server"},
                "clientSecret": {"name": "herdr-client"},
                "store": {
                    "secretName": "records-client",
                    "key": "AGENTIHOOKS_BUS_URL",
                    "namespace": "records",
                    "podLabels": {"app": "records"},
                    "port": 4222,
                },
            },
        },
    }


def render(config: dict[str, Any], chart: Path = CHART) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["helm", "template", "proof", str(chart), "--namespace", "hive-proof", "-f", "-"],
        input=yaml.safe_dump(config),
        text=True,
        capture_output=True,
        check=False,
    )


def documents(config: dict[str, Any]) -> list[dict[str, Any]]:
    result = render(config)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def resource(docs: list[dict[str, Any]], kind: str, suffix: str) -> dict[str, Any]:
    matches = [doc for doc in docs if doc["kind"] == kind and doc["metadata"]["name"].endswith(suffix)]
    assert len(matches) == 1, (kind, suffix, matches)
    return matches[0]


@pytest.mark.parametrize("members", [1, 2])
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.feature("hive-herdr-pod")
def test_herdr_off_preserves_the_whole_original_render(tmp_path: Path, members: int, explicit: bool) -> None:
    config = values(members, enabled=False)
    if not explicit:
        config["workers"].pop("herdr")
    baseline = tmp_path / "chart"
    shutil.copytree(CHART, baseline)
    (baseline / "templates/hive-herdr.yaml").unlink(missing_ok=True)
    archived = BASELINE.read_text()
    marker = "          env:\n"
    assert archived.count(marker) == 1
    archived = archived.replace(marker, marker + '            {{- include "swarm.expertEnv" $root | nindent 12 }}\n', 1)
    (baseline / "templates/worker-hive.yaml").write_text(archived)
    original, current = render(config, baseline), render(config)
    assert original.returncode == 0, original.stderr
    assert current.returncode == 0, current.stderr
    assert current.stdout == original.stdout


@pytest.mark.feature("hive-herdr-pod")
def test_herdr_has_one_small_account_free_pod_and_a_stable_ssh_identity() -> None:
    docs = documents(values())
    helper = resource(docs, "Deployment", "-hive-herdr")
    worker = resource(docs, "StatefulSet", "-worker-hive")
    pod = helper["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert helper["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "1"
    assert helper["spec"]["replicas"] == 1
    assert len(pod["containers"]) == 1 and not pod.get("initContainers")
    assert pod["automountServiceAccountToken"] is False
    assert container["image"] == worker["spec"]["template"]["spec"]["containers"][0]["image"]
    assert container["command"] == ["/usr/bin/tini", "--", "/bin/bash", "/opt/hive-herdr/start.sh"]
    from scripts.hive.names import valid

    assert container["args"] == ["hive-p7q9"]
    assert valid(container["args"][0])
    assert container["resources"]["requests"] == {"cpu": "100m", "memory": "256Mi"}
    assert container["resources"]["limits"]["memory"] == "256Mi"
    assert "envFrom" not in container
    env = {item["name"]: item for item in container["env"]}
    assert env["HOME"]["value"] == "/home/worker"
    assert env["AGENTIHOOKS_EXPERT_AGENT_CAP"]["value"] == "2"
    assert env["AGENTIHOOKS_EXPERT_EFFORT_MAX"]["value"] == "high"
    assert env["AGENTIHOOKS_SWARM_STORE"]["value"] == "records"
    assert env["AGENTIHOOKS_BUS"]["value"] == "nats"
    assert env["AGENTIHOOKS_BUS_URL"]["valueFrom"]["secretKeyRef"] == {
        "name": "records-client",
        "key": "AGENTIHOOKS_BUS_URL",
    }
    assert set(env) == {
        "HOME",
        "HIVE_HERDR_HOME",
        "AGENTIHOOKS_HOME",
        "AGENTIHOOKS_SWARM_STORE",
        "AGENTIHOOKS_BUS",
        "AGENTIHOOKS_BUS_BIND",
        "AGENTIHOOKS_BUS_URL",
        "HIVE_HERDR_TARGETS",
        "HIVE_HERDR_IDENTITY_FILE",
        "HIVE_HERDR_KNOWN_HOSTS_FILE",
        "AGENTIHOOKS_EXPERT_AGENT_CAP",
        "AGENTIHOOKS_EXPERT_EFFORT_MAX",
    }
    targets = json.loads(env["HIVE_HERDR_TARGETS"]["value"])
    assert targets == {
        str(
            i
        ): f"ssh://worker@proof-agentihooks-swarm-worker-hive-{i}.proof-agentihooks-swarm-worker-hive.hive-proof.svc:2222"
        for i in range(2)
    }
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    assert volumes["home"] == {"name": "home", "emptyDir": {}}
    assert all("hostPath" not in volume and "persistentVolumeClaim" not in volume for volume in volumes.values())
    mounted = {v["secret"]["secretName"]: v["secret"]["items"] for v in volumes.values() if "secret" in v}
    assert mounted == {
        "herdr-server": [
            {"key": "host_key", "path": "host_key"},
            {"key": "authorized_keys", "path": "authorized_keys"},
        ],
        "herdr-client": [{"key": "worker_key", "path": "worker_key"}, {"key": "known_hosts", "path": "known_hosts"}],
    }
    service = resource(docs, "Service", "-hive-herdr")
    assert service["spec"]["selector"] == helper["spec"]["selector"]["matchLabels"]
    assert service["spec"]["type"] == "LoadBalancer"
    assert service["spec"]["loadBalancerSourceRanges"] == ["192.0.2.0/24"]
    assert service["spec"]["ports"] == [{"name": "ssh", "port": 2222, "targetPort": "ssh", "protocol": "TCP"}]


def memory(docs: list[dict[str, Any]], suffix: str = "-hive-herdr") -> tuple[str, str]:
    sizes = resource(docs, "Deployment", suffix)["spec"]["template"]["spec"]["containers"][0]["resources"]
    return sizes["requests"]["memory"], sizes["limits"]["memory"]


@pytest.mark.parametrize("members", [1, 2])
@pytest.mark.parametrize(("agents", "size"), [(14, "640Mi"), (16, "704Mi"), (20, "832Mi")])
@pytest.mark.feature("hive-herdr-pod")
def test_herdr_memory_grows_with_the_most_agents_its_hive_may_hold(members: int, agents: int, size: str) -> None:
    config = values(members)
    config["workers"]["maxAgents"] = agents
    assert memory(documents(config)) == (size, size)


@pytest.mark.feature("hive-herdr-pod")
def test_herdr_memory_is_sized_by_the_values_of_each_hive() -> None:
    config = values()
    extra = copy.deepcopy(config["workers"])
    extra.pop("replicas")
    extra.update(name="second", maxAgents=10, credentialSecret={"name": "second-member", "key": "credential"})
    extra["herdr"].update(
        hiveCode="hive-q8r2",
        serverSecret={"name": "second-server"},
        clientSecret={"name": "second-client"},
        baseMemoryMi=100,
        memoryPerAgentMi={"request": 20, "limit": 40},
    )
    config["workers"]["hives"] = [extra]
    docs = documents(config)
    assert memory(docs) == ("256Mi", "256Mi")
    assert memory(docs, "-hive-herdr-second") == ("300Mi", "500Mi")


@pytest.mark.parametrize(
    "sizes",
    [
        {"baseMemoryMi": 0},
        {"memoryPerAgentMi": {"request": 0}},
        {"memoryPerAgentMi": {"request": 32, "limit": 16}},
    ],
)
@pytest.mark.feature("hive-herdr-pod")
def test_herdr_refuses_memory_that_cannot_hold_its_agents(sizes: dict[str, Any]) -> None:
    config = values()
    config["workers"]["herdr"].update(sizes)
    result = render(config)
    assert result.returncode != 0, result.stdout
    assert "workers.herdr needs a positive baseMemoryMi and memoryPerAgentMi" in result.stderr


@pytest.mark.feature("hive-herdr-pod")
def test_herdr_configures_the_records_connector_without_saved_hive_settings() -> None:
    from scripts.events.config import store_config

    config = values()
    config["workers"]["herdr"]["store"]["credentialsKey"] = "credentials"
    helper = resource(documents(config), "Deployment", "-hive-herdr")
    env = helper["spec"]["template"]["spec"]["containers"][0]["env"]
    resolved = {item["name"]: item["value"] for item in env if "value" in item}
    resolved.update({"AGENTIHOOKS_HOME": "/proof/no-saved-settings"})
    for item in env:
        if "valueFrom" in item:
            ref = item["valueFrom"]["secretKeyRef"]
            assert ref["name"] == "records-client"
            resolved[item["name"]] = (
                "-----BEGIN NATS USER JWT-----\nproof-only\n------END NATS USER JWT------"
                if ref["key"] == "credentials"
                else "nats://records:4222"
            )
    bus = store_config(resolved)
    assert resolved["AGENTIHOOKS_BUS_BIND"] == "1"
    assert bus.backend == "nats"
    assert bus.url == "nats://records:4222"
    assert bus.credentials == "-----BEGIN NATS USER JWT-----\nproof-only\n------END NATS USER JWT------"


@pytest.mark.parametrize("members", [1, 2])
@pytest.mark.feature("hive-herdr-pod")
def test_workers_keep_their_readiness_rollout_and_reservations_without_waiting_for_herdr(members: int) -> None:
    original, enabled = documents(values(members, enabled=False)), documents(values(members))
    kind = "StatefulSet" if members == 2 else "Deployment"
    before = resource(original, kind, "-worker-hive")
    after = copy.deepcopy(resource(enabled, kind, "-worker-hive"))
    pod = after["spec"]["template"]["spec"]
    public = next(volume for volume in pod["volumes"] if volume["name"] == "herdr-public")
    assert public["secret"]["secretName"] == "herdr-client"
    assert public["secret"]["items"] == [{"key": "worker_key.pub", "path": "authorized_keys"}]
    pod["volumes"].remove(public)
    container = pod["containers"][0]
    mount = next(mount for mount in container["volumeMounts"] if mount["name"] == "herdr-public")
    assert mount["readOnly"] is True
    container["volumeMounts"].remove(mount)
    env = next(item for item in container["env"] if item["name"] == "HIVE_SSH_AUTHORIZED_KEYS_FILE")
    assert env["value"] == "/run/hive-join/ssh/authorized_keys /run/herdr-public/authorized_keys"
    env["value"] = "/run/hive-join/ssh/authorized_keys"
    assert after == before
    if members == 2:
        assert resource(original, "PodDisruptionBudget", "-worker-hive") == resource(
            enabled, "PodDisruptionBudget", "-worker-hive"
        )
        assert after["spec"]["updateStrategy"] == {"type": "RollingUpdate"}


@pytest.mark.feature("hive-herdr-pod")
def test_herdr_network_opens_only_the_computer_its_workers_dns_and_one_store() -> None:
    docs = documents(values())
    helper = resource(docs, "Deployment", "-hive-herdr")
    worker = resource(docs, "StatefulSet", "-worker-hive")
    spec = resource(docs, "NetworkPolicy", "-hive-herdr")["spec"]
    helper_peer = {"podSelector": {"matchLabels": helper["spec"]["selector"]["matchLabels"]}}
    worker_peer = {"podSelector": {"matchLabels": worker["spec"]["selector"]["matchLabels"]}}
    assert spec["podSelector"] == helper_peer["podSelector"]
    assert spec["policyTypes"] == ["Ingress", "Egress"]
    assert spec["ingress"] == [{"ports": [{"port": 2222, "protocol": "TCP"}]}]
    assert spec["egress"] == [
        {"to": [worker_peer], "ports": [{"port": 2222, "protocol": "TCP"}]},
        {
            "to": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                    "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                }
            ],
            "ports": [{"port": 53, "protocol": "UDP"}, {"port": 53, "protocol": "TCP"}],
        },
        {
            "to": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "records"}},
                    "podSelector": {"matchLabels": {"app": "records"}},
                }
            ],
            "ports": [{"port": 4222, "protocol": "TCP"}],
        },
    ]
    assert resource(docs, "NetworkPolicy", "-herdr-workers")["spec"] == {
        "podSelector": worker_peer["podSelector"],
        "policyTypes": ["Ingress"],
        "ingress": [{"from": [helper_peer], "ports": [{"port": 2222, "protocol": "TCP"}]}],
    }


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("hiveCode", ""),
        ("hiveCode", "p7q9"),
        ("serverSecret.name", ""),
        ("clientSecret.name", ""),
        ("service.loadBalancerSourceRanges", ["0.0.0.0/0"]),
        ("store.podLabels", {}),
        ("store.namespace", ""),
        ("store.secretName", ""),
        ("store.port", 0),
        ("serverSecret.name", "worker-member"),
        ("clientSecret.name", "worker-member"),
        ("clientSecret.name", "herdr-server"),
    ],
)
@pytest.mark.feature("hive-herdr-pod")
def test_herdr_refuses_missing_identity_shared_credentials_or_broad_network(field: str, replacement: Any) -> None:
    config = values()
    target = config["workers"]["herdr"]
    parts = field.split(".")
    for part in parts[:-1]:
        target = target[part]
    target[parts[-1]] = replacement
    result = render(config)
    assert result.returncode != 0, result.stdout
    assert "herdr" in result.stderr.lower()


@pytest.mark.feature("hive-herdr-pod")
def test_each_additional_hive_has_its_own_helper_targets_and_keys() -> None:
    config = values()
    extra = copy.deepcopy(config["workers"])
    extra.pop("replicas")
    extra.update(name="second", credentialSecret={"name": "second-member", "key": "credential"})
    extra["herdr"].update(
        hiveCode="hive-q8r2", serverSecret={"name": "second-server"}, clientSecret={"name": "second-client"}
    )
    config["workers"]["hives"] = [extra]
    docs = documents(config)
    container = resource(docs, "Deployment", "-hive-herdr-second")["spec"]["template"]["spec"]["containers"][0]
    assert container["args"] == ["hive-q8r2"]
    targets = json.loads(next(item["value"] for item in container["env"] if item["name"] == "HIVE_HERDR_TARGETS"))
    assert all("-worker-hive-second-" in target for target in targets.values())
    assert len([doc for doc in docs if doc["kind"] == "Deployment" and "-hive-herdr" in doc["metadata"]["name"]]) == 2
