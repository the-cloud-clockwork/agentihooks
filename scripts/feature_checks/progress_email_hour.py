"""Live check that the operator's progress email keeps its hour, played over a made up record, so no email is asked for."""

from datetime import UTC, datetime

FIRST = int(datetime(2026, 12, 25, 2, 43, tzinfo=UTC).timestamp())
CADENCE = 4 * 3600


def kept() -> bool:
    """Whether four emails, each sent a little after a check that runs twice an hour, go out four hours apart, and the
    late alarm of a fifth that never went out names the check that should have sent it."""
    from scripts.swarm import progress_email, seat_crons

    record = progress_email.Record(
        state={"enabled": True, "cadence_hours": 4}, history={}, lock=None, set_at=FIRST, review=None
    )
    try:
        progress_email.sent(record, {"left": 1, "commits": []}, FIRST)
    except ValueError:
        if record["history"]:
            return False
    else:
        return False
    sent: list[int] = []
    for check in range(FIRST, FIRST + 4 * CADENCE, 1800):
        if progress_email.lock(record, "probe", check + 5):
            progress_email.review_save(
                record,
                {
                    "digest": "probe",
                    "author": "probe",
                    "reviewer": "reader",
                    "verdict": "ok",
                    "facts": [{"fact": "one left", "verdict": "right", "looked_at": "isolated probe"}],
                    "doc_at": check,
                    "left_at": check,
                },
                check + 10,
            )
            progress_email.approve(record, {"left": 1, "commits": [], "digest": "probe"}, check + 20, "probe")
            progress_email.sent(record, {"left": 1, "commits": [], "digest": "probe"}, check + 100)
            sent.append(check)
    missed = FIRST + 4 * CADENCE
    on_time = seat_crons.missed_check(record, missed + seat_crons.OVERDUE_S) == missed
    return on_time and sent == [FIRST + turn * CADENCE for turn in range(4)]
