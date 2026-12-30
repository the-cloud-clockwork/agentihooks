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


@pytest.mark.feature("connector-tools")
def test_brain_compatibility_reads_connector_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config
    from hooks.connectors import host

    settings = Mock(return_value={"BRAIN_ENABLED": True, "BRAIN_CHANNEL": "brain"})
    monkeypatch.setattr(host, "connector_settings", settings, raising=False)
    logged = Mock()
    monkeypatch.setattr(config, "_BRAIN_COMPAT_WARNED", False, raising=False)
    monkeypatch.setattr("hooks.common.log", logged)
    assert "BRAIN_ENABLED" not in vars(config)
    assert config.BRAIN_ENABLED is True
    assert config.BRAIN_CHANNEL == "brain"
    assert settings.call_count == 2
    assert logged.call_count == 1
    with pytest.raises(AttributeError):
        getattr(config, "UNKNOWN_BRAIN_SETTING")


@pytest.mark.feature("connector-tools")
def test_brain_compatibility_reload_delegates_to_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config
    from hooks.connectors import host

    reload = Mock(return_value={"reloaded": True})
    monkeypatch.setattr(host, "reload_settings", reload, raising=False)
    assert config.reload_brain_env(force=True) == {"reloaded": True}
    reload.assert_called_once_with(force=True)
