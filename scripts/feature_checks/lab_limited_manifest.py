"""Live check that the CI lab holds a commit until a rate limit on its test manifest is over, never counts one as a
failed fetch and still refuses the commit at the tenth true failure, asked of the installed code over records in
memory."""

import json
from collections.abc import Callable
from dataclasses import asdict
from typing import Any, cast
from unittest.mock import MagicMock, patch

REPO = "https://github.com/probe/probe"
START_S = 1_800_000_000
STEP_S = 60
LIMIT_S = 3600
FAILURES = 10


def _starts(error: Callable[[int], Exception], passes: int) -> tuple[list[int], bool]:
    """Return the passes, one a minute, that started a commit whose start ends in the error of its time, and whether it
    still waits after them."""
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.units import Priority
    from scripts.swarm import fresh_proof

    proof = cast(Any, fresh_proof)
    client = proof._lab_client(proof._LabRecords())
    settings = scheduler.Settings(frozenset({"probe"}), STEP_S * 500)
    engine: Any = scheduler.Scheduler(client, cast(Any, None), cast(Any, MagicMock()), settings)
    request = GradeRequest(REPO, "a" * 40, "b" * 40, Priority.PULL_REQUEST, "probe", False)
    held = {"request": asdict(request), "lane": "probe", "ref": "", "since": 0}
    client.hset(scheduler.WAITING, "probe", json.dumps(held))
    started: list[int] = []
    for number in range(passes):
        now_s = START_S + number * STEP_S
        with (
            patch.object(engine, "_start", side_effect=error(now_s)) as start,
            patch.object(engine, "_refuse", return_value=[]),
        ):
            engine._release(now_s * 1000)
        if start.called:
            started.append(number)
    return started, bool(client.hgetall(scheduler.WAITING))


def waits() -> bool:
    """Whether one limit holds the commit for its whole hour, twenty limits in a row do not refuse it and ten true
    failures do."""
    from scripts.ci_lab import manifests

    end = LIMIT_S // STEP_S
    one = _starts(lambda now_s: manifests.FetchLimited("probe", max(now_s, START_S + LIMIT_S)), end + 1)
    many = _starts(lambda now_s: manifests.FetchLimited("probe", now_s + STEP_S), 2 * FAILURES)
    failed = _starts(lambda _: manifests.FetchUnanswered("probe"), 2 * FAILURES)
    return (one, many, failed) == (
        ([0, end], True),
        (list(range(2 * FAILURES)), True),
        (list(range(FAILURES)), False),
    )
