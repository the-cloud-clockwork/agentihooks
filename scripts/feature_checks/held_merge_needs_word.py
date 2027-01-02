"""Live check of the installed merge pass over one green task held in memory: it queues nothing while the task is held
for the word of a seat, puts the pull request back into draft, and queues it once the ledger took the release."""

from contextlib import redirect_stderr
from dataclasses import replace
from io import StringIO
from typing import Any
from unittest.mock import MagicMock, patch

SLUG = "probe"
NOW_MS = 1_800_000_000_000
URL = "https://github.com/o/r/pull/7"
HEAD = "a" * 40


def holds() -> bool:
    """Whether the hold stops the pass, no other seat may clear it and the release of its seat lets the pass queue."""
    from scripts.swarm import merge_queue, naming, ready, waits
    from scripts.swarm.ledger_events import PullRequest
    from scripts.swarm_ledger import merge_hold

    agent, slave = naming.build("engineer", "abcdef", 1), naming.build("slave", "abcdef", 2)
    other, seat = naming.build("slave", "abcdef", 3), f"slave@{SLUG}"
    row: dict[str, Any] = {"id": SLUG, "state": "pr", "awaiting": ready.AWAITING, "pr_url": URL, "claimed_by": agent}
    row[merge_hold.FIELD] = seat
    pull = [PullRequest("OPEN", None, 1, False, True, head=HEAD)]
    found = ready.held_record(URL, HEAD, "", agent, NOW_MS)
    queued: list[str] = []

    def draft(url: str, wanted: bool) -> None:
        pull[0] = replace(pull[0], draft=wanted)

    def queue(action: str, url: str, **_: Any) -> dict[str, Any]:
        queued.append(action)
        return {}

    def read(url: str) -> PullRequest:
        return pull[0]

    def seat_of(slug: str, name: str) -> str:
        return {slave: seat, other: f"slave-2@{slug}"}.get(name, "")

    def green(target: str, head: str) -> bool:
        return True

    def turn(now: int = NOW_MS) -> list[str]:
        run = ready.Pass(MagicMock(), SLUG, MagicMock(), read, read, now, queue, journal=MagicMock(), draft=draft)
        return ready.merge_pass(run, {SLUG: dict(row)})

    def release(by: str) -> dict[str, Any]:
        record = {"seat": seat, "by": by, "at": NOW_MS, "url": URL}
        return {merge_hold.FIELD: "", merge_hold.RELEASE: record}

    with (
        patch.object(ready, "record", return_value=found),
        patch.object(ready, "save"),
        patch.object(merge_queue, "building", return_value=0),
        patch.object(waits, "required_green", green),
    ):
        turn()
        held = not queued and pull[0].draft
        refused = merge_hold.write_refusal(row, release(other), other, naming.lane_of, seat_of)
        taken = not merge_hold.write_refusal(row, release(slave), slave, naming.lane_of, seat_of)
        row.update(release(slave))
        turn()
        legacy = held and seat in refused and taken and queued == ["queue"] and not pull[0].draft
        earliest, latest = "2027-01-02T14:54:00Z", "2027-01-02T15:03:00Z"
        row[merge_hold.RELEASE].update(earliest=earliest, latest=latest)
        windows: list[bool] = []
        for now, allowed in ((1798901542000, False), (1798902181000, False), (1798901880000, True)):
            queued.clear()
            found.clear()
            found.update(ready.held_record(URL, HEAD, "", agent, now))
            pull[0] = replace(pull[0], draft=True)
            output = StringIO()
            with redirect_stderr(output):
                turn(now)
            named = earliest in output.getvalue() and latest in output.getvalue()
            windows.append(queued == ["queue"] if allowed else not queued and named)
    return legacy and all(windows)
