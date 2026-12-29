"""The fresh session check of the FastMCP names and arguments the disclosure plan relies on."""

from collections.abc import Callable
from pathlib import Path

import pytest

from scripts import tool_deps
from scripts.feature_checks import fastmcp_api_contract
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("fastmcp-api-contract")
def test_the_registered_check_holds_on_the_installed_release() -> None:
    assert fresh_proof.CHECKS["fastmcp-api-contract"] is fastmcp_api_contract.read
    assert fastmcp_api_contract.read() is True
    assert fastmcp_api_contract.probe() is True


def _lost_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr("fastmcp.Client.complete")


def _lost_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    def call(self: object, name: str) -> None: ...

    monkeypatch.setattr("fastmcp.Client.call_tool_mcp", call)


def _lost_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(fastmcp_api_contract.CONTRACT, "planted", ("planted_package.name", ()))


@pytest.mark.feature("fastmcp-api-contract")
@pytest.mark.parametrize("broken", [_lost_name, _lost_argument, _lost_module])
def test_the_check_fails_once_a_listed_name_or_argument_is_gone(
    broken: Callable[[pytest.MonkeyPatch], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    broken(monkeypatch)
    assert fastmcp_api_contract.probe() is False


@pytest.mark.feature("fastmcp-api-contract")
def test_the_check_fails_once_the_installed_command_reports_a_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\nexit 1\n")
    python.chmod(0o755)
    monkeypatch.setattr(tool_deps, "command_python", lambda: python)
    assert fastmcp_api_contract.read() is False
