"""The fresh session check of refused session crons answers no once the guard passes a seat or refuses an outsider."""

import pytest

from hooks.context import master_coding, session_cron_guard
from scripts.feature_checks import session_cron_refused
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("session-cron-block")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["session-cron-refused"] is session_cron_refused.refused
    assert session_cron_refused.refused() is True


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize("answer", [None, session_cron_guard.REFUSAL], ids=["passes-all", "refuses-all"])
def test_the_check_fails_once_the_guard_answers_every_session_alike(
    monkeypatch: pytest.MonkeyPatch, answer: str | None
) -> None:
    monkeypatch.setattr(session_cron_guard, "refusal", lambda payload: answer)
    assert session_cron_refused.refused() is False


@pytest.mark.feature("session-cron-block")
def test_the_check_fails_once_the_guard_misses_the_seat_taken_by_hand(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_coding, "seat", lambda session_id: {})
    assert session_cron_refused.refused() is False
