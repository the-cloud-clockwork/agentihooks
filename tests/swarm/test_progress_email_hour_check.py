"""The fresh session check that the progress email goes out at the same hour of every cadence."""

from datetime import datetime

import pytest

from scripts.feature_checks import progress_email_hour
from scripts.swarm import fresh_proof, progress_email, seat_crons

pytestmark = pytest.mark.unit

CHECK = "progress-email-keeps-hour"


@pytest.mark.feature("progress-email-keeps-hour")
def test_the_check_passes_on_the_code_that_keeps_the_hour() -> None:
    assert fresh_proof.CHECKS[CHECK] is progress_email_hour.kept
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("progress-email-keeps-hour")
def test_the_check_fails_once_the_due_time_counts_from_the_send(monkeypatch: pytest.MonkeyPatch) -> None:
    def from_the_send(record: progress_email.Record) -> float:
        sent = record["history"].get("last_sent")
        return datetime.fromisoformat(sent).timestamp() + 4 * 3600 if sent else record["set_at"]

    monkeypatch.setattr(progress_email, "due_at", from_the_send)
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("progress-email-keeps-hour")
def test_the_check_fails_once_the_alarm_names_a_later_check(monkeypatch: pytest.MonkeyPatch) -> None:
    missed_check = seat_crons.missed_check

    def later(record: progress_email.Record | None, now: float) -> float | None:
        check = missed_check(record, now)
        return None if check is None else check + 1800

    monkeypatch.setattr(seat_crons, "missed_check", later)
    assert fresh_proof.CHECKS[CHECK]() is False
