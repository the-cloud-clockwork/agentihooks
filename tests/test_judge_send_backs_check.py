"""The fresh session check that each biased judge case has its own count of send backs."""

import json
from typing import Any

import pytest

from hooks.filters import rounds
from scripts.feature_checks import judge_send_backs
from scripts.swarm import fresh_proof


@pytest.mark.feature("judge-send-backs-per-case")
def test_the_check_passes_on_the_code_a_session_runs() -> None:
    assert fresh_proof.CHECKS["judge-send-backs-per-case"]() is True


@pytest.mark.feature("judge-send-backs-per-case")
def test_the_check_fails_when_the_count_forgets_the_case(monkeypatch: pytest.MonkeyPatch) -> None:
    def by_place(payload: dict[str, Any], where: tuple[Any, ...]) -> str:
        return json.dumps([payload["tool_name"], where])

    monkeypatch.setattr(rounds, "target", by_place)
    assert judge_send_backs.counted_per_case() is False


@pytest.mark.feature("judge-send-backs-per-case")
def test_the_check_fails_when_one_case_has_no_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    def never_counts(*_: object) -> int:
        return 0

    monkeypatch.setattr(rounds, "send_back", never_counts)
    assert judge_send_backs.counted_per_case() is False


@pytest.mark.feature("judge-filter-send-back-reset")
def test_the_reset_check_passes_on_the_code_a_session_runs() -> None:
    assert fresh_proof.CHECKS["judge-filter-send-back-reset"]() is True


@pytest.mark.feature("judge-filter-send-back-reset")
def test_the_reset_check_fails_when_a_clean_pass_keeps_the_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rounds, "reset", lambda *args: None)
    assert judge_send_backs.clean_pass_resets() is False


@pytest.mark.feature("judge-filter-send-back-reset")
def test_the_reset_check_fails_when_send_backs_have_no_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rounds, "send_back", lambda *args: 0)
    assert judge_send_backs.clean_pass_resets() is False
