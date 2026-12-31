"""One apply of the stack on real containers: a service the files no longer declare goes, everything declared stays."""

import io
import json
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.swarm import stack_init

pytest_plugins = ["tests.compose_images"]
pytestmark = pytest.mark.usefixtures("compose_images")

SERVICE: dict[str, Any] = {
    "image": "mirror.gcr.io/library/nginx:1.27-alpine",
    "healthcheck": {"test": ["CMD", "true"], "interval": "1s", "timeout": "3s", "retries": 30},
}
FRONTS = ("swarm-tailnet", "nats-tailnet")
RETIRED = "hive-tailnet"
COMMAND_S = 60


def write(path: Path, services: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"services": services}))
    return path


def docker(*args: str) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=COMMAND_S)
    assert done.returncode == 0, done.stderr
    return done.stdout


def containers(project: str) -> dict[str, str]:
    listing = docker(
        "ps",
        "--no-trunc",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--format",
        '{{.Label "com.docker.compose.service"}} {{.ID}}',
    )
    return dict(line.split() for line in listing.splitlines())


@pytest.fixture
def project() -> Iterator[str]:
    name = f"stack-retired-{uuid.uuid4().hex[:12]}"
    yield name
    docker("compose", "--project-name", name, "down", "--remove-orphans", "--timeout", "1")


@pytest.mark.feature("stack-retired-service-removed")
@pytest.mark.docker
@pytest.mark.timeout(180)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "plain"])
def test_one_apply_removes_a_retired_service_and_keeps_every_declared_one(
    tmp_path: Path, project: str, adopted: bool
) -> None:
    home = tmp_path / "swarm-stack"
    declared = dict.fromkeys(stack_init.SERVICES, SERVICE) | {"hive": SERVICE | {"profiles": ["join"]}}
    write(home / "compose.yaml", declared)
    write(home / stack_init.HOST, {})
    write(home / stack_init.ADOPTION, {})
    shutil.copyfile(stack_init.BUNDLED / "deploy/compose/tailnet.yaml", home / "deploy/compose/tailnet.yaml")
    adoption = f"SWARM_ADOPT_LEDGER_DIR={tmp_path}\nSWARM_ADOPT_HOME={tmp_path}\n" if adopted else ""
    (home / ".env").write_text(f"SWARM_COMPOSE_PROJECT={project}\n{adoption}")
    kept = (*stack_init.SERVICES, "hive", *(FRONTS if adopted else ()))
    older = write(tmp_path / "older.yaml", dict.fromkeys((*kept, RETIRED), SERVICE))
    docker("compose", "--project-name", project, "--file", str(older), "up", "--wait", "--pull", "never")
    before = containers(project)
    assert set(before) == {*kept, RETIRED}

    out = io.StringIO()
    assert stack_init.start(subprocess.run, home, COMMAND_S, out) == [], out.getvalue()

    after = containers(project)
    assert set(after) == set(kept), out.getvalue()
    untouched = ("hive", *(FRONTS if adopted else ()))
    assert {name: after[name] for name in untouched} == {name: before[name] for name in untouched}


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
@pytest.mark.docker
@pytest.mark.timeout(180)
def test_hosted_tailnet_start_brings_back_its_message_server_after_retirement(
    tmp_path: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "swarm-stack"
    assets = home / "deploy/compose"
    write(home / "compose.yaml", {"nats": SERVICE, "controller": SERVICE})
    write(home / stack_init.HOST, {})
    adopted = yaml.load((stack_init.BUNDLED / stack_init.ADOPTION).read_text(), Loader=yaml.BaseLoader)
    write(
        home / stack_init.ADOPTION,
        {name: {"profiles": adopted["services"][name]["profiles"]} for name in ("nats", "controller")},
    )
    write(assets / "tailnet.yaml", {"nats-tailnet": SERVICE | {"profiles": ["tailnet"]}})
    shutil.copyfile(stack_init.BUNDLED / "deploy/compose/start-tailnet.sh", assets / "start-tailnet.sh")
    (home / ".env").write_text("")
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for name, answer in (("agentihooks", "hosted"), ("tailscale", "100.64.1.1")):
        executable = binaries / name
        executable.write_text(f"#!/usr/bin/env bash\nset -euo pipefail\nprintf '%s\\n' {answer}\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(binaries), prepend=":")
    monkeypatch.setenv("SWARM_STACK_HOME", str(home))
    monkeypatch.setenv("SWARM_COMPOSE_PROJECT", project)
    assert containers(project) == {}
    result = subprocess.run(
        ["bash", str(assets / "start-tailnet.sh")], capture_output=True, text=True, timeout=COMMAND_S
    )
    assert result.returncode == 0, result.stderr
    assert set(containers(project)) == {"nats", "nats-tailnet"}
