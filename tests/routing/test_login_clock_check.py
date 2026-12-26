from pathlib import Path

import pytest

from scripts import master_claude_login as login
from scripts.feature_checks import login_clock_starts
from scripts.routing import login_clock
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("master-login-renewal-clock")
@pytest.mark.parametrize(
    ("broken", "value"),
    [
        ("", None),
        ("scripts.routing.login_clock.start", lambda: False),
        ("scripts.routing.login_clock.RENEW_MS", login_clock.RENEW_MS - 1),
        ("scripts.routing.login_clock.RENEW_MS", login_clock.RENEW_MS + 60_000),
        ("scripts.routing.login_clock.GAP_S", 0),
        ("scripts.master_claude_login.refused", lambda number: False),
        ("scripts.master_login_renewal.last_try", lambda number: None),
        ("scripts.operator_env.exported", lambda environ, names: {}),
        ("scripts.master_login_browser._found", lambda command, environ: None),
        ("scripts.master_login_browser.missing", lambda account, environ: []),
    ],
    ids=[
        "whole",
        "never started",
        "too late",
        "too early",
        "each hour",
        "refused waits",
        "try forgotten",
        "names not brought",
        "command not found",
        "silent",
    ],
)
def test_the_registered_check_fails_once_a_rule_of_the_clock_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str, value: object
) -> None:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    if broken:
        monkeypatch.setattr(broken, value)
    assert fresh_proof.CHECKS["login-clock-starts-renewal"] is login_clock_starts.started
    assert login_clock_starts.started() is not bool(broken)
    assert not (tmp_path / "ah").exists()
