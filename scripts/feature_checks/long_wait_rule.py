"""Live check that the rule is on: a wait for a time three hours away is long at once, one on a reply past an hour and
one on running checks never."""

HOUR_MS = 3_600_000
CHECKS = {"kind": "checks", "target": "https://github.com/o/r/pull/7"}


def judged() -> bool:
    """Whether the installed rule is on, frees the place of the first two waits and never that of the third."""
    from scripts.swarm import long_wait, waits

    at = waits.time_ms("2026-12-27T05:00Z") or 0
    timed = {"at": at, "until": at + 4 * HOUR_MS, "reason": "", "on": {"kind": "time", "target": "2026-12-27T08:00Z"}}
    asked = {"at": at, "until": at + 12 * HOUR_MS, "reason": "", "on": {"kind": "reply", "target": "r1"}}
    running = {**asked, "on": CHECKS}
    return (
        bool(at)
        and long_wait.GATE.default_mode == "enforce"
        and long_wait.why(timed, at, at) == "it waits until 2026-12-27T08:00Z"
        and bool(long_wait.why(asked, at, at + HOUR_MS + 60_000))
        and not long_wait.why(running, at, at + 11 * HOUR_MS)
    )


def read_together() -> bool:
    """Whether the installed reader asks the store for the waits of fifty agents in one batch and for none alone."""
    from unittest.mock import MagicMock, patch

    from scripts.hive import scope
    from scripts.swarm import idle, naming
    from scripts.swarm.store import PREFIX

    names = [f"w{number}" for number in range(50)]
    redis = MagicMock()
    batch = redis.pipeline.return_value.__enter__.return_value
    batch.execute.return_value = [{"1": name} for name in names]
    with (
        patch.object(naming.NameRegistry, "aliases_each", return_value={name: [] for name in names}),
        patch.object(scope, "joined", return_value=[]),
    ):
        stored = idle.stored_waits(redis, "probe", {name: (name, PREFIX) for name in names})
    return (
        stored == {name: {"1": name} for name in names} and batch.execute.call_count == 1 and not redis.hgetall.called
    )
