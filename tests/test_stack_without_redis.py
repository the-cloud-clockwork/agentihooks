"""The Compose stack with no value set runs on NATS and starts no Redis."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.events.config import CREATE_ENV, creates_store

ROOT = Path(__file__).resolve().parents[1]
GUARDED = '"1${SWARM_REDIS_PASSWORD:+ no, move the keys of the old Redis first}"'
STACK = ROOT / "scripts/swarm/stack"
FILES = [ROOT / "compose.yaml", STACK / "compose.yaml"]
OVERLAYS = [ROOT / "deploy/compose/host.yaml", STACK / "deploy/compose/host.yaml"]
PROCESSES = ("swarm", "api", "controller", "hive")


def read(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())


def unset(value: object) -> str:
    """What Compose puts there when the shell and the env file name nothing."""
    return re.sub(r"\$\{\w+:([-+])([^{}]*)\}", lambda found: found[2] if found[1] == "-" else "", str(value))


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("path", FILES, ids=["repository", "packaged"])
def test_the_stack_holds_no_redis_service_volume_port_or_password(path: Path) -> None:
    stack = read(path)
    assert "redis" not in stack["services"]
    assert set(stack["volumes"]) == {"swarm-data", "nats-data"}
    left = [line.strip() for line in path.read_text().splitlines() if "redis" in line.lower()]
    assert left == ["AGENTIHOOKS_SWARM_REDIS_URL: ${AGENTIHOOKS_SWARM_REDIS_URL:-}", f"{CREATE_ENV}: {GUARDED}"]
    assert ":?" not in path.read_text()


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("path", FILES, ids=["repository", "packaged"])
@pytest.mark.parametrize("service", PROCESSES)
def test_every_process_of_the_stack_gets_the_store_and_the_nats_address(path: Path, service: str) -> None:
    environment = {name: unset(value) for name, value in read(path)["services"][service]["environment"].items()}
    assert environment["AGENTIHOOKS_SWARM_REDIS_URL"] == ""
    assert environment["AGENTIHOOKS_BUS"] == "nats"
    assert environment["AGENTIHOOKS_BUS_URL"] == "nats://nats:4222"
    assert environment["AGENTIHOOKS_SWARM_STORE_CREATE"] == "1"
    assert set(read(path)["services"][service]["depends_on"]) >= {"nats"}


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("path", FILES, ids=["repository", "packaged"])
@pytest.mark.parametrize("service", PROCESSES)
def test_a_stack_that_still_holds_a_redis_password_opens_no_empty_store(path: Path, service: str) -> None:
    raw = read(path)["services"][service]["environment"][CREATE_ENV]
    held = re.sub(r"\$\{SWARM_REDIS_PASSWORD:\+([^{}]*)\}", r"\1", raw)
    nats = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://nats:4222"}
    assert creates_store({**nats, CREATE_ENV: unset(raw)})
    assert held != raw and not creates_store({**nats, CREATE_ENV: held})


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("path", OVERLAYS, ids=["repository", "packaged"])
def test_the_nats_port_is_published_only_behind_a_required_login(path: Path) -> None:
    assert "ports" not in read(ROOT / "compose.yaml")["services"]["nats"]
    nats = read(path)["services"]["nats"]
    assert nats["ports"] == ["${SWARM_BIND:-127.0.0.1}:${SWARM_NATS_PORT:-4222}:4222"]
    assert nats["environment"]["SWARM_NATS_PASSWORD"].startswith("${SWARM_NATS_PASSWORD:?")
    config = (path.parent / "nats/host.conf").read_text()
    assert re.search(r"authorization\s*\{\s*user: swarm\s+password: \$SWARM_NATS_PASSWORD\s*\}", config)
