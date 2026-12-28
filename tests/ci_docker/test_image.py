"""The Docker sidecar image: what it is built from, how it is named and what proves it before it is published."""

import re
import subprocess
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci_branch_lanes import problems

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "docker/ci-docker"
DOCKERFILE = FOLDER / "Dockerfile"
WORKFLOW = ROOT / ".github/workflows/ci-docker-image.yml"
EXAMPLE = ROOT / "deploy/helm/agentihooks-ci-runners/examples/docker.yaml"


def workflow() -> dict[Any, Any]:
    return yaml.safe_load(WORKFLOW.read_text())


@pytest.mark.feature("ci-docker-image-proven-before-it-is-published")
def test_every_part_of_the_image_comes_from_one_docker_release() -> None:
    text = DOCKERFILE.read_text()
    releases = re.findall(r"^FROM docker:(\S+)-dind", text, re.MULTILINE)
    releases += re.findall(r"--branch docker-v(\S+) ", text)
    releases += re.findall(r"^RUN VERSION=(\S+) ", text, re.MULTILINE)
    assert len(releases) == 4
    [release] = set(releases)
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", release)


@pytest.mark.feature("ci-docker-image-proven-before-it-is-published")
def test_a_change_on_dev_builds_proves_and_then_publishes_the_image() -> None:
    found = workflow()
    assert set(found[True]) == {"push"}
    assert found[True]["push"]["branches"] == ["dev"]
    assert "docker/ci-docker/**" in found[True]["push"]["paths"]
    assert problems(found) == []
    [job] = found["jobs"].values()
    assert job["permissions"] == {"contents": "read", "packages": "write"}
    runs = [step.get("run", "") for step in job["steps"]]
    assert runs[-1] == 'docker push "$IMAGE"'
    assert [index for index, run in enumerate(runs) if "docker push" in run] == [len(runs) - 1]
    assert all(not step.get("continue-on-error") for step in job["steps"])


@pytest.mark.feature("ci-docker-image-proven-before-it-is-published")
def test_the_workflow_runs_every_proof() -> None:
    started = {"own-disk.sh", "large-image-rounds.sh", "volatile-layers.sh", "pod-end.sh"}
    text = WORKFLOW.read_text()
    assert set(re.findall(r"bash docker/ci-docker/prove/(\S+)", text)) == started
    called = {
        name for script in started for name in re.findall(r"/([a-z-]+\.sh)\"", (FOLDER / "prove" / script).read_text())
    }
    assert {path.name for path in (FOLDER / "prove").iterdir()} == started | called


@pytest.mark.feature("ci-docker-image-proven-before-it-is-published")
def test_the_example_names_the_image_of_the_dockerfile() -> None:
    named = subprocess.run(["bash", FOLDER / "tag.sh"], capture_output=True, text=True, check=True).stdout.strip()
    docker, runner, digest = named.split("-")
    assert f"\nFROM docker:{docker}-dind\n" in DOCKERFILE.read_text()
    assert DOCKERFILE.read_text().startswith(f"FROM ghcr.io/actions/actions-runner:{runner} AS runner\n")
    assert digest == sha256(DOCKERFILE.read_bytes()).hexdigest()[:12]
    assert "agentihooks-ci-docker:$(bash docker/ci-docker/tag.sh)" in WORKFLOW.read_text()
    spec = yaml.safe_load(EXAMPLE.read_text())["gha-runner-scale-set"]["template"]["spec"]
    [sidecar] = spec["initContainers"]
    assert sidecar["image"] == f"ghcr.io/the-cloud-clockwork/agentihooks-ci-docker:{named}"
    assert "--feature=containerd-snapshotter=false" in sidecar["args"]
    switches = {entry["name"]: entry["value"] for entry in sidecar["env"]}
    assert (switches["DOCKER_OWN_DISK"], switches["DOCKER_OVERLAY_VOLATILE"]) == ("1", "1")
