from __future__ import annotations

import subprocess

import pytest

from scripts import mcp_config
from scripts.feature_checks import mcp_config_formats as check
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk"), pytest.mark.feature("mcp-config-client-formats")]


@pytest.mark.feature("mcp-config-client-formats")
def test_registered_check_exercises_all_five_public_formats() -> None:
    assert fresh_proof.CHECKS["mcp-config-client-formats"] is check.read
    assert check.read() is True


@pytest.mark.parametrize("client", check.FORMATS)
@pytest.mark.parametrize("kind", ["url", "command"])
@pytest.mark.feature("mcp-config-client-formats")
def test_a_format_that_loses_registration_fields_fails(monkeypatch: pytest.MonkeyPatch, client: str, kind: str) -> None:
    render = mcp_config.render

    def broken(format: str, name: str, entry: dict[str, object]) -> str:
        return "{}" if format == client and kind in entry else render(format, name, entry)

    monkeypatch.setattr(mcp_config, "render", broken)
    monkeypatch.setattr(check, "printed", lambda format: mcp_config.render(format, check.NAME, check.ADDRESS))
    assert check.probe() is False


@pytest.mark.feature("mcp-config-client-formats")
def test_a_lost_public_command_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(client: str) -> str:
        raise subprocess.CalledProcessError(2, ["agentihooks", "mcp", "config", "--format", client])

    monkeypatch.setattr(check, "printed", refused)
    assert check.probe() is False
