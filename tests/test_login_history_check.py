from pathlib import Path

import pytest

from scripts import master_claude_login as login
from scripts.feature_checks import login_history
from scripts.swarm import fresh_proof


@pytest.mark.feature("master-login-history")
@pytest.mark.parametrize(
    ("broken", "value"),
    [
        ("", None),
        ("scripts.master_login_history.share", None),
        ("scripts.master_login_history.rows", []),
        ("scripts.master_login_history.words", "  login on probe-machine, probe-key"),
        ("scripts.claude_login._history", None),
    ],
)
def test_the_registered_check_fails_once_a_part_of_the_history_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str, value: object
) -> None:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    if broken:
        monkeypatch.setattr(broken, lambda *_, **__: value)
    assert fresh_proof.CHECKS["login-history-shown"] is login_history.shown
    assert login_history.shown() is not bool(broken)
    assert not (tmp_path / "ah").exists()
