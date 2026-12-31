from unittest.mock import Mock

import pytest

from hooks.mcp import connectors

pytestmark = pytest.mark.unit


@pytest.mark.feature("connector-tools")
@pytest.mark.parametrize("action", ["status", "refresh"])
def test_deprecated_brain_tools_delegate_to_agentibrain(action: str, monkeypatch: pytest.MonkeyPatch) -> None:
    delegated = Mock(return_value='{"success": true}')
    monkeypatch.setattr(connectors, f"connector_{action}", delegated)
    alias = getattr(connectors, f"brain_{action}")
    assert alias(session_id="caller-session", cwd="/project") == delegated.return_value
    delegated.assert_called_once_with("agentibrain", "caller-session", "/project")
