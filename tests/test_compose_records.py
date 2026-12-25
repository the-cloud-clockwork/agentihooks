"""The Compose stack with no value set runs on NATS records and holds no Redis."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = [pytest.mark.unit, pytest.mark.feature("stack-starts-on-records")]

ROOT = Path(__file__).resolve().parents[1]
STACKS = ("compose.yaml", "scripts/swarm/stack/compose.yaml")
SWARM_SERVICES = ("swarm", "api", "controller", "hive")
SETTINGS = {
    "AGENTIHOOKS_SWARM_STORE": "records",
    "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
    "AGENTIHOOKS_BUS": "nats",
    "AGENTIHOOKS_BUS_URL": "nats://nats:4222",
}


def unset(text: str) -> str:
    """text as Compose resolves it in a shell that sets nothing; a value Compose demands fails the test."""
    assert not re.search(r"(?<!\$)\$\{\w+:?\?", text), "the stack demands a value"
    while re.search(r"(?<!\$)\$\{\w+:-[^${}]*\}", text):
        text = re.sub(r"(?<!\$)\$\{\w+:-([^${}]*)\}", r"\1", text)
    return text


def resolved(name: str) -> dict[str, Any]:
    return yaml.safe_load(unset((ROOT / name).read_text()))


@pytest.mark.parametrize("name", STACKS)
def test_the_stack_with_no_value_set_holds_no_redis(name: str) -> None:
    assert "redis" not in (ROOT / name).read_text().lower()
    assert sorted(resolved(name)["volumes"]) == ["nats-data", "swarm-data"]


@pytest.mark.parametrize("service", SWARM_SERVICES)
@pytest.mark.parametrize("name", STACKS)
def test_every_swarm_service_keeps_its_keys_in_the_stack_nats(name: str, service: str) -> None:
    held = resolved(name)["services"][service]
    assert {key: held["environment"].get(key) for key in SETTINGS} == SETTINGS
    assert held["depends_on"]["nats"]["condition"] == "service_healthy"


def test_the_stack_nats_has_no_port_until_the_overlay_gives_it_a_login() -> None:
    assert "ports" not in resolved("compose.yaml")["services"]["nats"]
    overlay = yaml.safe_load((ROOT / "deploy/compose/clients.yaml").read_text())["services"]["nats"]
    assert overlay["ports"] == ["${SWARM_BIND:-127.0.0.1}:${SWARM_NATS_PORT:-4222}:4222"]
    assert overlay["environment"]["SWARM_NATS_PASSWORD"].startswith("${SWARM_NATS_PASSWORD:?")
    assert overlay["command"][:2] == ["--config", "/etc/nats/clients.conf"]
    config = (ROOT / "deploy/compose/nats/clients.conf").read_text()
    assert re.search(r"authorization\s*\{\s*user: swarm\s+password: \$SWARM_NATS_PASSWORD\s*\}", config)


@pytest.mark.parametrize("name", ["adopt.yaml", "tailnet.yaml", "clients.yaml", "start-tailnet.sh"])
def test_no_overlay_names_a_redis(name: str) -> None:
    assert "redis" not in (ROOT / "deploy/compose" / name).read_text().lower()
