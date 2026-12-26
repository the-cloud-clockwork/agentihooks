"""Live check that a time limit of the operator names the expert whose order quotes it before the deadline, and that a
late limit with nobody on it still refuses a builder, asked of the installed code over a folder made up for it."""

from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory

from scripts.swarm import limits

WORDS = "Finish the probe in the next hour"
SET = datetime(2026, 12, 24, 20, 20, tzinfo=UTC)
LATE = SET + timedelta(hours=2)


def named() -> bool:
    """Whether only the expert on his order is named early, opens the builders past the deadline and closes them again
    once it is stopped."""
    with TemporaryDirectory() as folder:
        limits.hold(folder, WORDS, SET + timedelta(hours=1), SET)
        limits.staff(folder, "Another mission", "expert-1", SET)
        refused = bool(limits.refusal(folder, LATE))
        limits.staff(folder, f'His words: "{WORDS}."', "expert-2", SET)
        [limit] = limits.opened(folder)
        opened = limit.who == "expert-2" and not limits.refusal(folder, LATE)
        limits.leave(folder, "expert-2")
        return refused and opened and bool(limits.refusal(folder, LATE))
