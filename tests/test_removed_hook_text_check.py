"""The fresh session check that no hook of the installed build speaks the text of the removed modules."""

import pytest

from scripts.feature_checks import removed_hook_text
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("hook-modules-marked")
def test_the_registered_check_passes_on_hooks_without_the_removed_text() -> None:
    assert fresh_proof.CHECKS["removed-hook-text"] is removed_hook_text.silent
    assert removed_hook_text.silent() is True


@pytest.mark.feature("hook-modules-marked")
@pytest.mark.parametrize("text", removed_hook_text.REMOVED)
def test_the_registered_check_fails_once_a_session_is_told_a_removed_text(
    text: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(removed_hook_text, "SESSION", f"{removed_hook_text.SESSION}\nprint({text!r})\n")
    assert removed_hook_text.silent() is False


@pytest.mark.feature("hook-modules-marked")
def test_the_registered_check_fails_once_a_session_is_told_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(removed_hook_text, "SESSION", "")
    assert removed_hook_text.silent() is False
