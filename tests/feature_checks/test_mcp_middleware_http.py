from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("mcp-middleware-observability")
def test_the_registered_check_proves_http_listing_masking_and_request_logging() -> None:
    from scripts.feature_checks import mcp_middleware_http
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["mcp-middleware-http"] is mcp_middleware_http.read
    assert mcp_middleware_http.read() is True


@pytest.mark.feature("mcp-middleware-observability")
@pytest.mark.parametrize("broken", ["listing", "mask", "log"])
async def test_the_check_refuses_each_missing_observation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, broken: str
) -> None:
    from hooks import common, config
    from hooks.mcp import build_server
    from scripts.feature_checks import mcp_middleware_http

    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(common, "LOG_ENABLED", broken != "log")
    for key in ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_MCP_LOG"):
        monkeypatch.delenv(key, raising=False)
    server = build_server()
    if broken == "mask":
        monkeypatch.setattr(server, "_mask_error_details", False)
    if broken == "listing":

        async def nothing(**_kwargs: Any) -> list[Any]:
            return []

        monkeypatch.setattr(server, "list_tools", nothing)
    monkeypatch.setattr(mcp_middleware_http, "build_server", lambda: server)
    assert await mcp_middleware_http.probe() is False
