from pathlib import Path

import pytest

from scripts import master_claude_login as login
from scripts.feature_checks import login_stop_told
from scripts.swarm import fresh_proof


@pytest.mark.feature("master-login-stop-told")
@pytest.mark.parametrize(
    ("broken", "value"),
    [
        ("", None),
        ("scripts.routing.login_notices._mail", False),
        ("scripts.routing.login_notices._leave", False),
        ("scripts.routing.login_notices._critical", None),
        ("scripts.routing.login_notices._works", False),
        ("scripts.routing.login_notices._works", True),
        ("scripts.routing.login_notices._signed", ""),
        ("scripts.routing.login_notices.line", ""),
        ("scripts.master_login_renewal.needs_person", True),
        ("scripts.master_login_renewal.needs_person", False),
    ],
)
def test_the_registered_check_fails_once_a_part_of_the_notices_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str, value: object
) -> None:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    if broken:
        monkeypatch.setattr(broken, lambda *_, **__: value)
    assert fresh_proof.CHECKS["login-stop-told"] is login_stop_told.told
    assert login_stop_told.told() is not bool(broken)
    assert not (tmp_path / "ah").exists()


@pytest.mark.feature("master-login-stop-told")
def test_the_registered_check_fails_when_wrong_account_is_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import master_login_renewal as renewal

    monkeypatch.setattr(
        renewal,
        "PERSON",
        (
            "the browser authorization ended in captcha",
            "the browser authorization ended in signed_out",
        ),
    )
    assert not login_stop_told.told()
