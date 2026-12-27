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


def read_together() -> bool:
    """Whether the installed reader asks the store for the waits of fifty agents in one batch and for none alone."""
    from unittest.mock import MagicMock, patch

    from scripts.hive import scope
    from scripts.swarm import agent_reads, idle, naming
    from scripts.swarm.store import PREFIX

    names = [f"w{number}" for number in range(50)]
    redis = MagicMock()
    batch = redis.pipeline.return_value.__enter__.return_value
    batch.execute.return_value = [{"1": name} for name in names]
    with (
        patch.object(agent_reads, "resolutions", return_value={name: (name, PREFIX) for name in names}),
        patch.object(naming.NameRegistry, "aliases_each", return_value={name: [] for name in names}),
        patch.object(scope, "joined", return_value=[]),
    ):
        stored = idle.stored_waits(redis, "probe", names)
    return (
        stored == {name: {"1": name} for name in names} and batch.execute.call_count == 1 and not redis.hgetall.called
    )
