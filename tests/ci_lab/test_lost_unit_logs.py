"""A gate's check run shows, for each unit the lab lost, a log naming its workers and the retries it spent."""

from collections.abc import Callable

import pytest

from scripts.ci_lab import checks, failure_logs, outcomes, scheduler
from scripts.ci_lab.leases import Grant
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Unit
from tests.ci_lab.test_scheduler import HEAD_A, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab
TOKEN = "gh" + "p_" + "a" * 36
NO_VERDICT = "The lab lost this unit and reached no verdict on it: this is not a failed test or check.\n"
EXPIRED = "its worker stopped renewing the lease"


def opened(lab: Callable[..., Run], *units: Unit, retries: Policy = Policy()) -> Run:
    run = lab({HEAD_A: plan({"lint": units})}, retries=retries)
    run.push(HEAD_A)
    run.tick(1000)
    return run


def leased(run: Run, worker: str) -> Grant:
    return run.leases(100).lease(worker, 1, frozenset(), 0)[0]


def text(run: Run, gate: str = "lint") -> str:
    """Return the text GitHub is sent for the gate's last check run."""
    return checks.render([post[4] for post in run.lab.poster.posts if post[1] == gate][-1])["text"]


@pytest.mark.feature("lab-lost-unit-log")
def test_a_unit_lost_after_its_one_retry_shows_a_log_naming_both_workers_and_the_retry(lab: Callable[..., Run]) -> None:
    item = unit(1)
    run = opened(lab, item)
    leased(run, "worker-a")
    run.tick(1100)
    leased(run, "worker-b")
    run.tick(1300)

    assert run.lab.poster.moves(HEAD_A, "lint")[-1] == ("completed", "neutral")
    log = f"{NO_VERDICT}Attempt 1 on worker-a: {EXPIRED}\nAttempt 2 on worker-b: {EXPIRED}\nRetries spent: 1\n"
    listing = f"- static `{item.key}`\n"
    assert text(run) == f"Log tail of static `{item.key}`:\n```\n{log}\n```\n{listing}"
    assert text(run, scheduler.REQUIRED) == listing


@pytest.mark.feature("lab-lost-unit-log")
def test_a_failed_unit_s_log_comes_before_the_log_of_a_lost_one_on_a_red_check(lab: Callable[..., Run]) -> None:
    lost, failed = unit(1), unit(2)
    run = opened(lab, lost, failed, retries=Policy(lost=0))
    grants = {grant.job: grant for grant in (leased(run, "worker-a"), leased(run, "worker-b"))}
    run.finish(grants[scheduler.job_id(HEAD_A, failed)], outcomes.FAILED, {"seconds": 1.0})
    run.tick(1100)

    assert run.lab.poster.moves(HEAD_A, "lint")[-1] == ("completed", "failure")
    shown = text(run)
    assert 0 <= shown.index("unit log") < shown.index(NO_VERDICT)
    assert "Retries spent: 0\n" in shown


@pytest.mark.feature("lab-lost-unit-log")
def test_the_log_of_a_unit_whose_worker_crashed_names_each_crash_with_secrets_redacted(lab: Callable[..., Run]) -> None:
    run = opened(lab, unit(1))
    for worker, at in (("worker-a", 1100), ("worker-b", 1300)):
        grant = leased(run, worker)
        assert run.leases(100).crash(grant.job, grant.token, f"OSError: no disk {TOKEN} {'x' * 1900}\n  frame")
        run.tick(at)

    shown = text(run)
    assert NO_VERDICT in shown
    for attempt, worker in ((1, "worker-a"), (2, "worker-b")):
        crash = f"{EXPIRED} after a crash: OSError: no disk [REDACTED:github_token] x"
        assert f"Attempt {attempt} on {worker}: {crash}" in shown
    assert "xx\nRetries spent: 1\n" in shown
    assert TOKEN not in shown
    assert "frame" not in shown


@pytest.mark.feature("lab-lost-unit-log")
def test_a_unit_whose_worker_reports_a_crash_after_the_retry_names_both_workers(lab: Callable[..., Run]) -> None:
    run = opened(lab, unit(1))
    run.finish(leased(run, "worker-a"), outcomes.CRASH)
    run.tick(1010)
    run.finish(leased(run, "worker-b"), outcomes.CRASH)
    run.tick(1020)
    ended = "its worker reported crash"
    assert f"Attempt 1 on worker-a: {ended}\nAttempt 2 on worker-b: {ended}\nRetries spent: 1\n" in text(run)


@pytest.mark.feature("lab-lost-unit-log")
def test_a_token_in_a_lost_worker_s_name_is_redacted(lab: Callable[..., Run]) -> None:
    run = opened(lab, unit(1), retries=Policy(lost=0))
    leased(run, TOKEN)
    run.tick(1100)
    assert f"Attempt 1 on [REDACTED:github_token]: {EXPIRED}\n" in text(run)


@pytest.mark.feature("lab-lost-unit-log")
def test_the_logs_of_lost_units_stay_within_the_read_bound(lab: Callable[..., Run]) -> None:
    units = tuple(unit(number) for number in range(failure_logs.READS + 5))
    run = opened(lab, *units, retries=Policy(lost=0))
    for _ in units:
        leased(run, "worker-a")
    run.tick(1100)
    assert text(run).count("Log tail of static ") == failure_logs.READS
