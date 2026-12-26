"""A hive joins a Compose stack that publishes its message server, and its password stands in no answer and no file."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from dotenv import dotenv_values

from scripts import openbao_kv
from scripts.events import config, nats
from scripts.events.config import BusConfig
from scripts.hive import auth, cli, join, server
from tests.events import nats_server

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[2]
OVERLAY = "deploy/compose/bus-login.yaml"
WORD = "hidden-word_1"
RECORD = "openbao:k8s/stack-bus"
BAO = {openbao_kv.URL_ENV: "https://bao.example.test", openbao_kv.TOKEN_ENV: "bao-word"}
PROCESSES = ("swarm", "api", "controller", "hive")


def _rendered(service: str, settings: dict[str, str]) -> dict[str, str]:
    """The environment Compose gives a service of the stack its owner starts with these settings."""

    def value(found: re.Match[str]) -> str:
        name, kind, other = found.groups()
        held = settings.get(name, "")
        if kind == ":?":
            assert held, f"{name} is required"
        return (other if held else "") if kind == ":+" else held or (other if kind == ":-" else "")

    raw: dict[str, Any] = {}
    for name in ("compose.yaml", OVERLAY):
        raw |= yaml.safe_load((ROOT / name).read_text())["services"][service]["environment"]
    return {name: re.sub(r"\$\{(\w+)(:[-?+])([^{}]*)\}", value, str(text)) for name, text in raw.items()}


def _owner(address: str) -> dict[str, str]:
    return {
        "SWARM_NATS_PASSWORD": WORD,
        "SWARM_BUS_URL": address,
        "SWARM_BUS_CREDENTIALS": RECORD,
        "SWARM_OPENBAO_URL": BAO[openbao_kv.URL_ENV],
        "SWARM_OPENBAO_TOKEN": "stack-word",
    }


@pytest.fixture
def address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The published message server of the stack, on the configuration the stack ships."""
    monkeypatch.setenv("SWARM_NATS_PASSWORD", WORD)
    shipped = (ROOT / "deploy/compose/nats/host.conf").read_text()
    conf = tmp_path / "host.conf"
    conf.write_text(shipped.replace("http_port: 8222\n", "").replace("/data", str(tmp_path / "data")))
    command = [nats_server.binary(), "-c", str(conf), "-a", "127.0.0.1", "-p"]
    with nats_server.on_free_port(lambda port: [*command, str(port)], tmp_path / "nats.log") as port:
        yield f"nats://127.0.0.1:{port}"


@pytest.fixture
def records(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    read: list[tuple[str, str]] = []

    def record(bao: openbao_kv.OpenBao, path: str) -> tuple[dict[str, str], int]:
        read.append((bao.token, path))
        return {"credentials": f"swarm:{WORD}\n"}, 1

    monkeypatch.setattr(openbao_kv, "read", record)
    return read


@pytest.mark.feature("compose-bus-login-reference")
def test_a_hive_joins_a_stack_with_a_published_message_server_and_nobody_writes_a_setting(
    address: str, records: list[tuple[str, str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = _rendered("hive", _owner(address))
    stack = nats.open_bus(BusConfig.from_environ(endpoint))
    monkeypatch.setattr(auth, "refresh", lambda redis, credential: {"id": "m1", "name": "hive-m1"})
    with monkeypatch.context() as serving:
        for name, value in endpoint.items():
            serving.setenv(name, value)
        answer = json.dumps(server._grant(object(), "led", None))  # pyright: ignore[reportArgumentType]
    monkeypatch.setattr(cli, "_post", lambda *args: json.loads(answer))
    invite, home = tmp_path / "invite", tmp_path / "home"
    member = auth.env_text("https://hub.example.test", {"id": "m1", "ledger_credential": "led"})
    invite.write_text(member + "".join(f"{name}={value}\n" for name, value in BAO.items()))

    assert join.enroll(invite, {"AGENTIHOOKS_HOME": str(home)}) == "m1"

    saved = {name: value or "" for name, value in dotenv_values(home / auth.ENV_FILE, interpolate=False).items()}
    hive = nats.open_bus(BusConfig.from_environ(saved))
    try:
        assert hive._nc.is_connected
        assert saved[config.URL_ENV] == address
        assert saved[config.CREDENTIALS_ENV] == RECORD
        assert config.on_records(saved)
        assert [token for token, _ in records] == ["stack-word", "bao-word"]
        for text in (answer, (home / auth.ENV_FILE).read_text()):
            assert WORD not in text
            assert "stack-word" not in text
    finally:
        hive.close()
        stack.close()


@pytest.mark.feature("compose-bus-login-reference")
@pytest.mark.parametrize("service", PROCESSES)
def test_every_process_of_the_stack_gets_the_reference_and_no_password(service: str) -> None:
    environment = _rendered(service, _owner("nats://swarm.example.test:4222"))

    assert environment[config.URL_ENV] == "nats://swarm.example.test:4222"
    assert environment[config.CREDENTIALS_ENV] == RECORD
    assert (environment[openbao_kv.URL_ENV], environment[openbao_kv.TOKEN_ENV]) == (
        BAO[openbao_kv.URL_ENV],
        "stack-word",
    )
    assert WORD not in json.dumps(environment)


@pytest.mark.feature("compose-bus-login-reference")
@pytest.mark.parametrize("name", ["SWARM_BUS_CREDENTIALS", "SWARM_OPENBAO_URL", "SWARM_OPENBAO_TOKEN"])
def test_the_overlay_asks_for_each_setting_it_needs(name: str) -> None:
    with pytest.raises(AssertionError, match=f"{name} is required"):
        _rendered("hive", {**_owner("nats://swarm.example.test:4222"), name: ""})
