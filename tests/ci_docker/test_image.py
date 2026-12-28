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


def stand_in(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(f"#!/bin/sh\n{text}")
    (folder / name).chmod(0o755)


@pytest.mark.feature("ci-docker-image-proven-before-it-is-published")
@pytest.mark.parametrize(
    ("error", "new"),
    [
        ("", "new=false\n"),
        ("failed to resolve reference: not found", "new=true\n"),
        ("manifest unknown", "new=true\n"),
        ("received unexpected HTTP status: 503 Service Unavailable", None),
        ("denied: denied", None),
    ],
)
def test_a_registry_fault_never_replaces_a_published_image(tmp_path: Path, error: str, new: str | None) -> None:
    pull = 'if [ "$1" = pull ] && [ -n "$ERROR" ]; then echo "$ERROR" >&2; exit 1; fi\n'
    stand_in(tmp_path, "docker", f'{pull}echo "$*" >> "$RUNNER_TEMP/calls"\n')
    output = tmp_path / "output"
    done = subprocess.run(
        ["bash", FOLDER / "build.sh"],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "ERROR": error,
            "IMAGE": "image",
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode == 0) is (new is not None), done.stderr
    assert (output.read_text() if output.exists() else None) == new
    built = [line for line in (tmp_path / "calls").read_text().splitlines() if "build" in line] if new else []
    assert bool(built) is (new == "new=true\n")
    assert all("--provenance=false" in line for line in built)


@pytest.mark.feature("ci-docker-image-proven-before-it-is-published")
def test_the_rounds_turn_the_order_and_run_both_sizes(tmp_path: Path) -> None:
    rounds = tmp_path / "large-image-rounds.sh"
    rounds.write_text((FOLDER / "prove/large-image-rounds.sh").read_text())
    (tmp_path / "large-image.sh").write_text('echo "$2|$SET|$CPUS|$MEMORY|$DATA|$1" >> "$LOG"\n')
    stand_in(tmp_path, "docker", "")
    log = tmp_path / "log"
    subprocess.run(
        ["bash", rounds],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "ROUNDS": "2",
            "LARGE_SOURCE": "large",
            "RUNNER_TEMP": str(tmp_path),
            "LOG": str(log),
        },
        check=True,
        capture_output=True,
    )
    off, on = "other-box", "other-box this-box"
    assert log.read_text().splitlines() == [
        f"{number}|{layout}|{nodes}"
        for number, order in ((1, (off, on)), (2, (on, off)))
        for layout in ("small|2|5Gi|", "large|8|8Gi|/var/lib/dind")
        for nodes in order
    ]


@pytest.mark.feature("ci-docker-image-proven-before-it-is-published")
def test_the_proofs_hold_what_they_count() -> None:
    disk = (FOLDER / "prove/own-disk.sh").read_text()
    for verb in ("conv=fsync", "docker restart", "docker cp", "docker build ", "kind create cluster"):
        assert verb in disk
    assert 'test "$after" -eq "$before"' in disk
    assert 'test "$control" -gt "$after"' in disk
    layers = (FOLDER / "prove/volatile-layers.sh").read_text()
    for verb in ("docker stop", "docker start", "docker kill", "docker commit", "--builder own --load", "kind load"):
        assert verb in layers
    assert "invalid argument|incompat" in layers
    end = (FOLDER / "prove/pod-end.sh").read_text()
    for store in ("containerd", "classic"):
        assert f'"{store} running 0" "{store} running 1"' in end
        assert f'test "${{end["{store} running 1"]}}" -lt 300' in end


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
