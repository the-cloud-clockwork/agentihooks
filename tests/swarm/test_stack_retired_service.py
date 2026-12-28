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

from scripts.swarm import stack_init

pytest_plugins = ["tests.compose_images"]
pytestmark = [
    pytest.mark.docker,
    pytest.mark.usefixtures("compose_images"),
    pytest.mark.feature("stack-retired-service-removed"),
]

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
    docker("compose", "--project-name", project, "--file", str(older), "up", "--detach", "--pull", "never")
    before = containers(project)
    assert set(before) == {*kept, RETIRED}

    out = io.StringIO()
    assert stack_init.start(subprocess.run, home, COMMAND_S, out) == [], out.getvalue()

    after = containers(project)
    assert set(after) == set(kept), out.getvalue()
    untouched = ("hive", *(FRONTS if adopted else ()))
    assert {name: after[name] for name in untouched} == {name: before[name] for name in untouched}
