import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "deploy/helm/agentihooks-swarm"
BASELINE = Path(__file__).parent / "fixtures/hive-masters-off/worker-hive.yaml"
pytestmark = [
    pytest.mark.unit,
    pytest.mark.feature("hive-masters-chart"),
]


@pytest.fixture(autouse=True)
def isolated_helm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    helm = shutil.which("helm")
    assert helm is not None, "helm is required to prove the rendered chart"
    tools = tmp_path / "tools"
    tools.mkdir()
    shutil.copy2(helm, tools / "helm")
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")


def values(members: int = 1, enabled: bool = True) -> dict[str, Any]:
    return {
        "hiveOnly": True,
        "workers": {
            "replicas": 1,
            "members": members,
            "maxAgents": 2,
            "credentialSecret": {"name": "worker-member", "key": "credential"},
            "envFromSecrets": ["worker-settings"],
            "rollout": {"enabled": True},
            "masters": {
                "enabled": enabled,
                "credentialSecret": {"name": "master-member", "key": "credential"},
                "envFromSecrets": ["master-settings"],
                "services": ["openbao", "claude-login"],
                "ssh": {"enabled": True, "port": 2223},
                "maxAgents": 2,
                "memoryPerAgentMi": {"request": 850, "limit": 850},
                "baseMemoryMi": 100,
            },
        },
    }


def render(config: dict[str, Any], chart: Path = CHART) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["helm", "template", "proof", str(chart), "-f", "-"],
        input=yaml.safe_dump(config),
        text=True,
        capture_output=True,
        check=False,
    )


def documents(config: dict[str, Any]) -> list[dict[str, Any]]:
    result = render(config)
    assert result.returncode == 0, result.stderr
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def hive(docs: list[dict[str, Any]], members: int) -> dict[str, Any]:
    kind = "StatefulSet" if members == 2 else "Deployment"
    matches = [
        document
        for document in docs
        if document["kind"] == kind and document["metadata"]["name"].endswith("-worker-hive")
    ]
    assert len(matches) == 1
    return matches[0]


def environment(container: dict[str, Any]) -> dict[str, str]:
    return {entry["name"]: entry["value"] for entry in container["env"] if "value" in entry}


def mounted_secrets(pod: dict[str, Any], container: dict[str, Any]) -> set[str]:
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    return {entry["secretRef"]["name"] for entry in container.get("envFrom", []) if "secretRef" in entry} | {
        volumes[mount["name"]]["secret"]["secretName"]
        for mount in container.get("volumeMounts", [])
        if "secret" in volumes[mount["name"]]
    }


@pytest.mark.parametrize("members", [1, 2])
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.feature("hive-masters-chart")
def test_masters_off_preserves_the_whole_original_render(tmp_path: Path, members: int, explicit: bool) -> None:
    config = values(members, enabled=False)
    if not explicit:
        config["workers"].pop("masters")
    baseline = tmp_path / "chart"
    shutil.copytree(CHART, baseline)
    archived = BASELINE.read_text()
    marker = "          env:\n"
    assert archived.count(marker) == 1
    archived = archived.replace(marker, marker + '            {{- include "swarm.expertEnv" $root | nindent 12 }}\n', 1)
    (baseline / "templates/worker-hive.yaml").write_text(archived)
    original, current = render(config, baseline), render(config)
    assert original.returncode == 0, original.stderr
    assert current.returncode == 0, current.stderr
    expected_dns = '      dnsConfig:\n        options:\n          - name: ndots\n            value: "1"\n'
    assert current.stdout.count(expected_dns) == 1
    assert current.stdout.replace(expected_dns, "", 1) == original.stdout


@pytest.mark.parametrize("members", [1, 2])
@pytest.mark.feature("hive-masters-chart")
def test_masters_adds_an_isolated_unprivileged_container_and_keeps_worker_resources(members: int) -> None:
    config = values(members)
    docs = documents(config)
    pod = hive(docs, members)["spec"]["template"]["spec"]
    containers = {container["name"]: container for container in pod["containers"]}
    assert set(containers) == {"worker-hive", "masters"}
    worker, masters = containers["worker-hive"], containers["masters"]
    off = values(members, enabled=False)
    original_worker = hive(documents(off), members)["spec"]["template"]["spec"]["containers"][0]
    assert worker["resources"] == original_worker["resources"]
    security = masters["securityContext"]
    assert security["runAsUser"] == 10002
    assert security["runAsGroup"] == 10002
    assert security.get("runAsNonRoot", pod["securityContext"].get("runAsNonRoot")) is True
    assert security["allowPrivilegeEscalation"] is False
    assert security.get("privileged", False) is False
    assert security["capabilities"]["drop"] == ["ALL"]
    assert pod.get("shareProcessNamespace", False) is False
    assert mounted_secrets(pod, masters) == {"master-member", "master-settings"}
    assert mounted_secrets(pod, masters).isdisjoint(mounted_secrets(pod, worker))
    worker_mounts = {mount["mountPath"]: mount for mount in worker["volumeMounts"]}
    master_mounts = {mount["mountPath"]: mount for mount in masters["volumeMounts"]}
    master_home = next(mount for path, mount in master_mounts.items() if path.startswith("/home/"))
    worker_home = next(mount for path, mount in worker_mounts.items() if path.startswith("/home/"))
    assert master_home["name"] != worker_home["name"]
    assert master_mounts["/tmp"]["name"] != worker_mounts["/tmp"]["name"]
    assert masters["readinessProbe"]["exec"]["command"][-1] == "ready"
    drain = " ".join(masters["lifecycle"]["preStop"]["exec"]["command"])
    assert "hive drain --wait" in drain
    env = environment(masters)
    assert env["HIVE_READY_FILE"] == "/tmp/hive-ready"
    assert env["HIVE_SSH_PORT"] == "2223"
    assert set(env["HIVE_MASTER_SERVICES"].split()) == {"openbao", "claude-login"}
    assert any(port["containerPort"] == 2223 for port in masters["ports"])
    for side in ("requests", "limits"):
        memory = masters["resources"][side]["memory"]
        assert re.fullmatch(r"[0-9]+Mi", memory)
        assert int(memory[:-2]) >= 100 + 1700 // members
    assert (
        len(
            [
                document
                for document in docs
                if document["kind"] in {"Deployment", "StatefulSet"}
                and document["metadata"]["labels"].get("app.kubernetes.io/component") == "worker-hive"
            ]
        )
        == 1
    )
    if members == 2:
        budget = next(
            document
            for document in docs
            if document["kind"] == "PodDisruptionBudget"
            and document["metadata"]["labels"].get("app.kubernetes.io/component") == "worker-hive"
        )
        assert budget["spec"]["minAvailable"] == 1
        assert hive(docs, members)["spec"]["updateStrategy"] == {"type": "RollingUpdate"}


@pytest.mark.parametrize(
    ("worker_secret", "master_source"),
    [
        ("credential", "credential"),
        ("credential", "environment"),
        ("environment", "credential"),
        ("environment", "environment"),
        ("ca", "environment"),
        ("brain", "environment"),
        ("github", "environment"),
    ],
)
@pytest.mark.feature("hive-masters-chart")
def test_masters_refuses_every_secret_also_given_to_workers(worker_secret: str, master_source: str) -> None:
    config = values()
    worker = config["workers"]
    if worker_secret == "credential":
        worker["credentialSecret"]["name"] = "shared"
    elif worker_secret == "environment":
        worker["envFromSecrets"] = ["shared"]
    elif worker_secret == "ca":
        worker["caSecret"] = {"name": "shared", "key": "ca.pem"}
    elif worker_secret == "brain":
        worker["brainBinding"] = {"secretName": "shared", "key": "binding.json"}
    else:
        worker["githubAuth"] = {"secretName": "shared"}
    if master_source == "credential":
        worker["masters"]["credentialSecret"]["name"] = "shared"
    else:
        worker["masters"]["envFromSecrets"] = ["shared"]
    result = render(config)
    assert result.returncode != 0
    assert "secret" in result.stderr.lower() or "credential" in result.stderr.lower()


def test_masters_refuses_shared_processes() -> None:
    config = values()
    config["workers"]["shareProcessNamespace"] = True
    result = render(config)
    assert result.returncode != 0
    assert "process" in result.stderr.lower()


@pytest.mark.parametrize("base", [0, -1])
def test_masters_requires_a_positive_measured_idle_memory_base(base: int) -> None:
    config = values()
    config["workers"]["masters"]["baseMemoryMi"] = base
    result = render(config)
    assert result.returncode != 0
    assert "base" in result.stderr.lower() or "memory" in result.stderr.lower()


@pytest.mark.parametrize("members", [1, 2])
def test_node_storage_prepares_private_masters_folders(members: int) -> None:
    config = values(members)
    config["workers"]["node"] = "proof-node"
    config["hiveStorage"] = {"default": {"homes": "/var/lib/hive/homes", "tmp": "/var/lib/hive/tmp"}}
    docs = documents(config)
    pod = hive(docs, members)["spec"]["template"]["spec"]
    masters = next(container for container in pod["containers"] if container["name"] == "masters")
    mounts = {
        mount["name"]
        for mount in masters["volumeMounts"]
        if mount["mountPath"] == "/tmp" or mount["mountPath"].startswith("/home/")
    }
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    paths = [volumes[name]["hostPath"]["path"] for name in mounts]
    assert len(set(paths)) == 2
    job = next(
        document for document in docs if document["kind"] == "Job" and "-storage" in document["metadata"]["name"]
    )
    command = "\n".join(job["spec"]["template"]["spec"]["containers"][0]["command"])
    assert "10002:10002" in command
    assert re.search(r"chmod\s+0?700\b", command)
    if members == 1:
        for path in paths:
            assert Path(path).name in command
    else:
        for index in range(members):
            assert f"{hive(docs, members)['metadata']['name']}-{index}-masters" in command
