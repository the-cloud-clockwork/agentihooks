from pathlib import Path

import pytest

from hooks.context import rules_refresh
from scripts import mcp_daemon
from scripts.doctrine import cli
from scripts.feature_checks import doctrine_reload
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


@pytest.mark.feature("doctrine-reload")
def test_registered_check_passes_with_reload_behaviour(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert fresh_proof.CHECKS["doctrine-reload"] is doctrine_reload.holds
    monkeypatch.setattr(rules_refresh, "write_change_marker", lambda *args, **kwargs: None)
    assert doctrine_reload.played(tmp_path) is True
    assert doctrine_reload.holds() is True


@pytest.mark.feature("doctrine-reload")
@pytest.mark.parametrize("removed", ["command", "notice", "bound", "delivery", "catalog", "daemon", "alias", "inline"])
def test_check_fails_when_reload_behaviour_is_removed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, removed: str
) -> None:
    from scripts.doctrine import reload as reload_command
    from scripts.targets import claude_target

    assert doctrine_reload.played(tmp_path / "intact") is True
    if removed == "command":
        monkeypatch.setattr(cli, "reload", lambda args: 1)
    elif removed == "notice":
        monkeypatch.setattr(rules_refresh, "write_change_marker", lambda *args, **kwargs: None)
    elif removed == "bound":
        notice = rules_refresh.doctrine_change_notice
        monkeypatch.setattr(rules_refresh, "doctrine_change_notice", lambda before, after: notice(before, after) * 5)
    elif removed == "delivery":
        monkeypatch.setattr(rules_refresh, "maybe_inject", lambda session: None)
    elif removed == "catalog":
        monkeypatch.setattr(reload_command, "_drop_catalog", lambda: None)
    elif removed == "daemon":
        monkeypatch.setattr(mcp_daemon, "reload", lambda: False)
    elif removed == "alias":
        monkeypatch.setattr(
            claude_target.installer(), "_cmd_refresh_rules", lambda args: print("agentihooks doctrine reload")
        )
    else:
        monkeypatch.setattr(rules_refresh, "collect_profile_rules", lambda *args: "")
    assert doctrine_reload.played(tmp_path / "removed") is False
