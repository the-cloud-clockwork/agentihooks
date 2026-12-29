from pathlib import Path

import pytest

from scripts import master_claude_login as login
from scripts.feature_checks import login_renewed
from scripts.swarm import fresh_proof


@pytest.mark.feature("master-login-renew-beside-sessions")
@pytest.mark.parametrize(
    ("broken", "value"),
    [
        ("", None),
        ("scripts.master_claude_login.sync", login.CURRENT),
        ("scripts.master_claude_login.publish", False),
        ("scripts.master_login_profile_cli.verify", "probe@example.com"),
        ("scripts.master_login_renewal._ends", 0),
        ("scripts.master_login_renewal._unsaved", ""),
        ("scripts.routing.native_login.answered", False),
    ],
)
def test_the_registered_check_fails_once_a_part_of_the_renewal_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str, value: object
) -> None:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    if broken:
        monkeypatch.setattr(broken, lambda *_, **__: value)
    assert fresh_proof.CHECKS["login-renewed-beside-holder"] is login_renewed.renewed
    assert login_renewed.renewed() is not bool(broken)
    assert not (tmp_path / "ah").exists()
