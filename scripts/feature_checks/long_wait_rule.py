"""Live check that a wait for a time three hours away is long at once, and one on running checks only past an hour."""

HOUR_MS = 3_600_000
CHECKS = {"kind": "checks", "target": "https://github.com/o/r/pull/7"}


def judged() -> bool:
    """Whether the installed rule frees the place of the first and keeps the place of the second for one hour."""
    from scripts.swarm import long_wait, waits

    at = waits.time_ms("2026-12-27T05:00Z") or 0
    timed = {"at": at, "until": at + 4 * HOUR_MS, "reason": "", "on": {"kind": "time", "target": "2026-12-27T08:00Z"}}
    running = {"at": at, "until": at + 12 * HOUR_MS, "reason": "", "on": CHECKS}
    return (
        bool(at)
        and long_wait.why(timed, at, at) == "it waits until 2026-12-27T08:00Z"
        and not long_wait.why(running, at, at + HOUR_MS)
        and bool(long_wait.why(running, at, at + HOUR_MS + 60_000))
    )
