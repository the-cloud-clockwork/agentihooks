import pytest

from scripts import codex_refresh
from scripts.feature_checks import codex_newer_login
from scripts.swarm import fresh_proof


@pytest.mark.feature("codex-newer-login-taken-over")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["codex-newer-login"] is codex_newer_login.read
    assert codex_newer_login.read()


@pytest.mark.feature("codex-newer-login-taken-over")
def test_the_check_fails_once_nothing_is_taken_over(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_refresh, "take_over", lambda *_: 0)
    assert not codex_newer_login.read()


@pytest.mark.feature("codex-newer-login-taken-over")
def test_the_check_fails_once_an_older_copy_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_refresh, "_newer", lambda *_: True)
    assert not codex_newer_login.read()
