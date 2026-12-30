"""The fresh session check that the hold of a masters home keeps its ports while no server runs."""

import socket
from pathlib import Path

import pytest

from scripts import local_secret, port_owner, tool_deps
from scripts.feature_checks import own_ports_held
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


def _python(folder: Path, body: str) -> Path:
    """A stand in for the interpreter of the hold that runs this body instead."""
    stand_in = folder / "python"
    stand_in.write_text(f"#!/usr/bin/env bash\n{body}\n")
    stand_in.chmod(0o755)
    return stand_in


@pytest.mark.feature("own-servers-port-owner")
def test_the_registered_check_passes_while_the_hold_keeps_the_ports() -> None:
    assert fresh_proof.CHECKS["own-ports-held"] is own_ports_held.held
    assert own_ports_held.held() is True


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("body", ["exit 1", "echo held; cat"], ids=["it does not start", "it binds nothing"])
def test_the_registered_check_fails_without_a_hold(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str) -> None:
    stand_in = _python(tmp_path, body)
    monkeypatch.setattr(tool_deps, "command_python", lambda: stand_in)
    assert own_ports_held.held() is False


@pytest.mark.feature("own-servers-port-owner")
def test_the_registered_check_fails_when_a_listener_of_another_container_is_not_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(port_owner, "foreign", lambda _port: "")
    assert own_ports_held.held() is False


@pytest.mark.feature("own-servers-port-owner")
def test_the_registered_check_fails_when_the_server_of_the_home_cannot_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(_host: str, port: int) -> list[socket.socket]:
        raise port_owner.Taken(f"port {port} is already bound")

    monkeypatch.setattr(local_secret, "sockets", refused)
    assert own_ports_held.held() is False
