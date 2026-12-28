import json
from collections.abc import Callable
from dataclasses import asdict
from typing import Any, cast
from unittest.mock import MagicMock, patch

START_S = 1_800_000_000
STEP_S = 60
LIMIT_S = 3600
FAILURES = 10


def _starts(error: Callable[[int], Exception], passes: int) -> tuple[list[int], bool]:
    from scripts.ci_lab import head_bases, scheduler
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.units import Priority
    from scripts.swarm import fresh_proof

    proof = cast(Any, fresh_proof)
    client = proof._lab_client(proof._LabRecords())
    settings = scheduler.Settings(frozenset({"probe"}), STEP_S * 500)
    engine: Any = scheduler.Scheduler(client, cast(Any, None), cast(Any, MagicMock()), settings)
    request = GradeRequest(
        "https://github.com/probe/probe", "a" * 40, "", Priority.PROMOTION, "probe", False, gate=True
    )
    client.hset(
        scheduler.WAITING,
        "probe",
        json.dumps({"request": asdict(request), "lane": "probe", "ref": "", "since": 0}),
    )
    started: list[int] = []
    bases = MagicMock()
    for number in range(passes):
        now_s = START_S + number * STEP_S
        bases.gate_base.side_effect = error(now_s)
        with (
            patch.object(engine, "_start", side_effect=lambda *args: head_bases.read_again(request, bases)),
            patch.object(engine, "_refuse", return_value=[]),
        ):
            engine._release(now_s * 1000)
        if bases.gate_base.called:
            started.append(number)
        bases.reset_mock()
    return started, bool(client.hgetall(scheduler.WAITING))


def waits() -> bool:
    from scripts.ci_lab import head_bases, manifests
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.units import Priority
    from scripts.github_app import GitAuthRefused

    request = GradeRequest(
        "https://github.com/probe/probe", "a" * 40, "", Priority.PROMOTION, "probe", False, gate=True
    )
    bases = MagicMock()
    bases.gate_base.side_effect = GitAuthRefused("probe", 429, START_S + LIMIT_S)
    try:
        head_bases.resolved(request, bases, [])
    except manifests.FetchUnanswered as error:
        if not isinstance(error, manifests.FetchLimited) or error.until != START_S + LIMIT_S:
            return False
    else:
        return False
    end = LIMIT_S // STEP_S
    one = _starts(lambda now_s: GitAuthRefused("probe", 429, max(now_s, START_S + LIMIT_S)), end + 1)
    many = _starts(lambda now_s: GitAuthRefused("probe", 403, now_s + STEP_S), 2 * FAILURES)
    failed = _starts(lambda _: GitAuthRefused("probe"), 2 * FAILURES)
    attempts = iter(range(2 * FAILURES))
    mixed = _starts(
        lambda now_s: GitAuthRefused("probe") if next(attempts) % 2 else GitAuthRefused("probe", 429, now_s + STEP_S),
        2 * FAILURES,
    )
    return (one, many, failed, mixed) == (
        ([0, end], True),
        (list(range(2 * FAILURES)), True),
        (list(range(FAILURES)), False),
        (list(range(2 * FAILURES)), False),
    )
