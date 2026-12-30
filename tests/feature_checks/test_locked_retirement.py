"""The fresh session check that a locked assertion is replaced only with its written entry."""

from typing import Any

import pytest

from scripts import locked_tests
from scripts.feature_checks import locked_retirement
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("locked-assertion-retirement")
def test_the_registered_check_holds_and_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS["locked-assertion-retirement"] is locked_retirement.retired
    assert locked_retirement.retired() is True
    assert capsys.readouterr().out == ""


@pytest.mark.feature("locked-assertion-retirement")
def test_the_check_fails_once_an_entry_excuses_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def unread(base: dict[str, Any], *_: object) -> tuple[dict[str, Any], list[str]]:
        return base, []

    monkeypatch.setattr(locked_tests, "retire", unread)
    assert locked_retirement.retired() is False


@pytest.mark.feature("locked-assertion-retirement")
def test_the_check_fails_once_an_entry_needs_no_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    def taken(_: object) -> bool:
        return True

    monkeypatch.setattr(locked_tests, "_recorded", taken)
    assert locked_retirement.retired() is False


@pytest.mark.feature("locked-assertion-retirement")
def test_the_check_fails_once_a_silent_change_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    def blind(*_: object) -> list[str]:
        return []

    monkeypatch.setattr(locked_tests, "grade", blind)
    assert locked_retirement.retired() is False
