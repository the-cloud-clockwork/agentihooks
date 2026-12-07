"""Swarm and terminal worker image builds resolve the policies the worker lock names."""

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
NODE = ROOT / "docker/swarm-node"
TERMINAL = ROOT / "deploy/helm/agentihooks-swarm/ci/terminal-worker.Dockerfile"


def lock_policies() -> list[str]:
    tools = json.loads((NODE / "versions.lock").read_text())["tools"]
    return sorted({artifact["policy"] for artifact in tools.values() if "policy" in artifact})


def policy_source(policy: str) -> str:
    return os.path.normpath(Path("docker/swarm-node") / (NODE / policy).readlink())


def final_stage(dockerfile: str) -> str:
    return dockerfile.rsplit("\nFROM ", 1)[1]


def allowed(dockerignore: Path) -> set[str]:
    return {line[1:] for line in dockerignore.read_text().splitlines() if line.startswith("!")}


@pytest.mark.feature("swarm-image-lock-policy")
def test_the_worker_lock_names_the_shared_herdr_policy() -> None:
    assert lock_policies() == ["herdr.json"]
    assert policy_source("herdr.json") == "scripts/packaging/herdr.json"


@pytest.mark.feature("swarm-image-lock-policy")
@pytest.mark.parametrize("policy", lock_policies())
def test_the_swarm_image_final_stage_resolves_every_lock_policy(policy: str) -> None:
    stage = final_stage((ROOT / "Dockerfile").read_text())
    assert "--mount=type=bind,source=docker/swarm-node,target=/opt/swarm-node" in stage
    assert f"docker/swarm-node/{policy}" in allowed(ROOT / ".dockerignore")
    source = policy_source(policy)
    resolved = os.path.normpath(Path("/opt/swarm-node") / (NODE / policy).readlink())
    mounts = re.findall(r"--mount=type=bind,source=(\S+),target=(\S+)", stage)
    assert resolved in {
        os.path.normpath(Path(target) / Path(source).relative_to(origin))
        for origin, target in mounts
        if source.startswith(origin + "/")
    }
    assert {"scripts/", "scripts/**"} <= allowed(ROOT / ".dockerignore")


@pytest.mark.feature("swarm-image-lock-policy")
@pytest.mark.parametrize("policy", lock_policies())
def test_the_terminal_worker_package_stage_copies_every_lock_policy_beside_the_lock(policy: str) -> None:
    packages = TERMINAL.read_text().split("\nFROM ")[1]
    assert packages.startswith("mirror.gcr.io/library/python:") and " AS packages\n" in packages
    source = policy_source(policy)
    assert f"COPY {source} /opt/swarm-node/{policy}" in packages
    assert source in allowed(TERMINAL.with_name(TERMINAL.name + ".dockerignore"))


@pytest.mark.feature("swarm-image-lock-policy")
@pytest.mark.parametrize("dockerfile", [ROOT / "Dockerfile", TERMINAL], ids=lambda path: path.name)
def test_a_shell_package_list_that_cannot_load_fails_the_build(dockerfile: Path) -> None:
    text = dockerfile.read_text().replace("\\\n", " ")
    runs = [line for line in text.splitlines() if "shell-packages" in line]
    assert runs
    for run in runs:
        assert not re.search(r"apt-get install[^\n]*\$\(", run)
        assert re.search(r"&& packages=\$\(python [^)]*shell-packages[^)]*\)\s+&& ", run)
        assert re.search(r"apt-get install [^\n]*\$packages", run)
