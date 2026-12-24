"""A failed test unit's gate check shows the tail of its stored log, or names why it shows none."""

from collections.abc import Callable

import pytest

from scripts.ci_lab import checks, failure_logs, outcomes, scheduler
from scripts.ci_lab.checks import Output
from scripts.ci_lab.objects import unit_path, upload_path
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.store import Verdict
from scripts.ci_lab.units import Unit
from tests.ci_lab.test_scheduler import BASE, HEAD_A, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab
TOKEN = "gh" + "p_" + "a" * 36
FAILURE = "FAILED tests/test_x.py::test_y - AssertionError: assert 1 == 2\n"
BARE = f"units of unit on {HEAD_A} against {BASE}"


def opened(lab: Callable[..., Run], *units: Unit) -> Run:
    """Return a run whose head has one gate, unit, that fails on a unit's first failure."""
    run = lab({HEAD_A: plan({"unit": units})}, retries=Policy(lost=0, failed=0))
    run.push(HEAD_A)
    return run


def stored(run: Run, item: Unit, log: str) -> None:
    run.store.put(Verdict(item.kind, item.key, False, False, 1.0), {}, log.encode())


def output(run: Run, gate: str = "unit") -> Output:
    return [post[4] for post in run.lab.poster.posts if post[1] == gate][-1]


@pytest.mark.feature("lab-test-check-failure-report")
def test_a_failed_test_unit_s_gate_check_carries_the_redacted_tail_of_its_log(lab: Callable[..., Run]) -> None:
    failed, passed = unit(1, "test"), unit(2, "test")
    run = opened(lab, failed, passed)
    run.tick(1000)
    ended = {scheduler.job_id(HEAD_A, failed): outcomes.FAILED, scheduler.job_id(HEAD_A, passed): outcomes.PASSED}
    while grants := run.lease():
        log = f"head\n{'x' * 5000}\n{TOKEN}\n{FAILURE}".encode()
        run.lab.objects.write_once(upload_path(grants[0].job, "log"), log)
        run.finish(grants[0], ended[grants[0].job], {"seconds": 1.0}, log=False)
    run.tick(1100)

    assert run.lab.poster.moves(HEAD_A, "unit")[-1] == ("completed", "failure")
    tail = f"{'x' * 5000}\n[REDACTED:github_token]\n{FAILURE}"[-4096:]
    listing = f"- test `{failed.key}`\n- test `{passed.key}`\n"
    assert checks.render(output(run))["text"] == f"Log tail of test `{failed.key}`:\n```\n{tail}\n```\n{listing}"
    assert output(run).summary == f"2 {BARE}"
    assert "FAILED" not in checks.render(output(run, scheduler.REQUIRED))["text"]


@pytest.mark.feature("lab-test-check-failure-report")
def test_a_failed_test_unit_answered_from_the_store_carries_its_log(lab: Callable[..., Run]) -> None:
    item = unit(1, "test")
    run = opened(lab, item)
    stored(run, item, FAILURE)
    run.tick(1000)
    assert run.lab.poster.moves(HEAD_A, "unit") == [("completed", "failure")]
    assert FAILURE in checks.render(output(run))["text"]


@pytest.mark.feature("lab-test-check-failure-report")
@pytest.mark.parametrize("kind", ["static", "test"])
def test_a_failed_unit_with_no_readable_log_is_named_with_the_reason(lab: Callable[..., Run], kind: str) -> None:
    silent, expired, empty = unit(1, kind), unit(2, kind), unit(3, kind)
    run = opened(lab, silent, expired, empty)
    stored(run, expired, FAILURE)
    run.lab.objects.remove(unit_path(kind, expired.key, "log"))
    stored(run, empty, "")
    run.tick(1000)
    run.finish(run.lease()[0], outcomes.FAILED)
    run.tick(1100)
    assert output(run).logs == ()
    assert output(run).summary == (
        f"3 {BARE}"
        "\n2 failed units show no log here, because none is stored: the worker uploaded none or it expired: "
        f"{silent.key}, {expired.key}."
        f"\n1 failed units show no log here, because the stored log is empty: {empty.key}."
    )


@pytest.mark.feature("lab-test-check-failure-report")
def test_a_unit_whose_commit_is_no_longer_served_is_named_with_that_reason(lab: Callable[..., Run]) -> None:
    item = unit(1, "test")
    run = opened(lab, item)
    run.tick(1000)
    run.finish(run.lease()[0], outcomes.UNSERVED)
    run.tick(1100)
    assert run.lab.poster.moves(HEAD_A, "unit")[-1] == ("completed", "failure")
    assert output(run).summary == (
        f"1 {BARE}\n1 failed units show no log here, because GitHub no longer served their commit: {item.key}."
    )


@pytest.mark.feature("lab-test-check-failure-report")
@pytest.mark.parametrize(("count", "size", "shown", "fitted"), [(12, 5000, 8, (7, True)), (60, 10, 50, (50, False))])
def test_logs_past_the_bound_are_not_read_and_the_check_counts_them(
    lab: Callable[..., Run],
    monkeypatch: pytest.MonkeyPatch,
    count: int,
    size: int,
    shown: int,
    fitted: tuple[int, bool],
) -> None:
    assert failure_logs.READS == 50
    units = tuple(unit(number, "test") for number in range(count))
    run = opened(lab, *units)
    for item in units:
        stored(run, item, "y" * size)
    read, reads = run.lab.objects.read, []
    monkeypatch.setattr(run.lab.objects, "read", lambda path: reads.append(path) or read(path))
    run.tick(1000)
    assert len([path for path in reads if path.endswith("/log.txt")]) == shown
    assert [item for item, _ in output(run).logs] == list(units[:shown])
    unread = f"The logs of {count - shown} more failed units were not read for this check."
    assert output(run).summary == f"{count} {BARE}\n{unread}"
    text = checks.render(output(run))["text"]
    note = f"Log tails of {shown} failed units exceed half of GitHub's limit; the later ones are left out.\n"
    assert (text.count("Log tail of test "), note in text) == fitted
