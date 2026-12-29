from pathlib import Path

import pytest

from scripts import tool_deps
from scripts.feature_checks import registration_export
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

CARRIES_A_CALLER = """
import json, os
url = f"http://127.0.0.1:{os.environ['MCP_PORT']}/mcp"
print(json.dumps({"mcpServers": {"agentihooks": {"url": url, "headers": {"x-agentihooks-swarm": "${SWARM:-}"}}}}))
"""


@pytest.mark.feature("mcp-registration-export")
def test_the_registered_check_passes_on_the_printed_entry() -> None:
    assert fresh_proof.CHECKS["mcp-registration-export"] is registration_export.served
    assert registration_export.served() is True


@pytest.mark.feature("mcp-registration-export")
@pytest.mark.parametrize("program", ["print('{}')", "print('no such command')", CARRIES_A_CALLER])
def test_the_registered_check_fails_on_a_missing_entry_or_one_that_carries_a_caller(
    monkeypatch: pytest.MonkeyPatch, program: str
) -> None:
    monkeypatch.setattr(registration_export, "EXPORT", ("-c", program))
    assert registration_export.served() is False


@pytest.mark.feature("mcp-registration-export")
def test_the_registered_check_fails_once_the_server_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registration_export, "http_only", lambda: True)
    monkeypatch.setattr(tool_deps, "command_python", lambda: Path("/bin/false"))
    assert registration_export.served() is False
