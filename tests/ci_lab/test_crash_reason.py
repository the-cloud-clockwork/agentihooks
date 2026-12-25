"""A lab unit whose worker raises keeps its crash reason on the scheduler's record, so a lost unit names its cause after
its worker pod is gone."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import lease_api, outcomes, queue, worker
from scripts.ci_lab.retry import Policy
from tests.ci_lab import test_queue_steps_nats, test_worker
from tests.ci_lab.test_scheduler import HEAD_A, Run, pull_plan, unit
from tests.ci_lab.test_scheduler import lab as _runs
from tests.ci_lab.test_worker import UNIT_A, Clock, Counted, Signer, finished, found, pod

ample_memory_budget = test_worker.ample_memory_budget
clock = test_worker.clock
jobs = test_worker.jobs
lab = test_worker.lab
scheduler = test_worker.scheduler
sink = test_worker.sink
client = test_queue_steps_nats.client
url = test_queue_steps_nats.url
runs = _runs
JOB = "h1:test:a"


def crash(lease: worker.Lease, root: Path) -> worker.Finished:
    """Raise from an executor."""
    raise RuntimeError("unit process crashed")


def report(lab: Counted, job: str, token: str, reason: object) -> lease_api.Reply:
    """Post a crash reason to the lease API."""
    body = json.dumps({"job": job, "token": token, "reason": reason}).encode()
    return lease_api.respond(lab, Signer(""), "POST", "/crash", body)


@pytest.mark.feature("lab-unit-crash-reason")
def test_a_unit_that_raises_shows_its_exception_and_last_frames_after_its_lease_reaps(
    scheduler: str, lab: Counted, jobs: queue.Queue, clock: Clock, tmp_path: Path
) -> None:
    jobs.enqueue([UNIT_A], "h1", {})
    crashing = pod(scheduler, {"test": crash}, tmp_path)

    crashing.run_once()

    assert crashing.drain() == []
    assert found(jobs, JOB).state == "leased"
    clock.now += lab.ttl_ms + 1
    assert lab.reap(clock.now) == [(JOB, "pending")]
    [attempt] = found(jobs, JOB).lease_history
    reason = str(attempt["crash"])
    assert reason.startswith("RuntimeError: unit process crashed\n")
    assert ", in crash\n" in reason


@pytest.mark.feature("lab-unit-crash-reason")
def test_a_unit_that_finishes_cleanly_records_no_crash_reason(
    scheduler: str, jobs: queue.Queue, tmp_path: Path
) -> None:
    jobs.enqueue([UNIT_A], "h1", {})
    clean = pod(scheduler, {"test": lambda lease, root: finished(tmp_path, lease)}, tmp_path)

    clean.run_once()

    assert clean.drain() == []
    assert (found(jobs, JOB).outcome, found(jobs, JOB).lease_history) == ("passed", ())
    assert "crash" not in jobs.client.hgetall(f"{queue.PREFIX}job:{JOB}")


@pytest.mark.feature("lab-unit-crash-reason")
def test_a_long_exception_is_cut_to_the_bound_and_keeps_its_type_and_deepest_frame() -> None:
    def deepest() -> None:
        raise ValueError("x" * 10 * outcomes.CRASH_CHARS)

    with pytest.raises(ValueError) as raised:
        deepest()

    reason = worker.crash_reason(raised.value)
    assert len(reason) <= outcomes.CRASH_CHARS
    assert reason.startswith("ValueError: xxx")
    assert ", in deepest\n" in reason


@pytest.mark.feature("lab-unit-crash-reason")
def test_a_url_query_in_the_message_never_reaches_the_reason() -> None:
    error = OSError("PUT http://store/lab/report?X-Amz-Signature=abc&token=def refused, why?")

    assert worker.crash_reason(error) == "OSError: PUT http://store/lab/report refused, why?\n"

    with pytest.raises(ZeroDivisionError) as raised:
        "http://store/lab/report?X-Amz-Signature=abc" if 1 / 0 else ""

    reason = worker.crash_reason(raised.value)
    assert "http://store/lab/report" in reason
    assert "X-Amz-Signature" not in reason


@pytest.mark.feature("lab-unit-crash-reason")
def test_the_scheduler_bounds_the_reason_whatever_a_worker_sends(lab: Counted, jobs: queue.Queue, clock: Clock) -> None:
    jobs.enqueue([UNIT_A], "h1", {})
    [grant] = lab.lease("w1", 1, frozenset(), 0)

    assert report(lab, grant.job, grant.token, "\udcff" + "y" * 20_000) == (200, {"recorded": True})

    clock.now += lab.ttl_ms + 1
    lab.reap(clock.now)
    [attempt] = found(jobs, JOB).lease_history
    assert attempt["crash"] == "?" + "y" * (outcomes.CRASH_CHARS - 1)


@pytest.mark.feature("lab-unit-crash-reason")
def test_only_the_live_lease_token_records_a_reason(lab: Counted, jobs: queue.Queue) -> None:
    jobs.enqueue([UNIT_A], "h1", {})
    [grant] = lab.lease("w1", 1, frozenset(), 0)
    refused = (403, {"error": "lease token refused"})

    assert report(lab, grant.job, "wrong", "late") == refused
    assert report(lab, grant.job, "", "late") == refused
    assert report(lab, grant.job, grant.token, None) == (400, {"error": "bad request"})
    assert report(lab, grant.job, grant.token, "") == (400, {"error": "bad request"})
    assert lab.complete(grant.job, grant.token, "passed")
    assert report(lab, grant.job, grant.token, "late") == refused
    assert "crash" not in jobs.client.hgetall(f"{queue.PREFIX}job:{JOB}")


@pytest.mark.feature("lab-unit-crash-reason")
def test_each_attempt_keeps_its_own_reason_on_redis_and_on_records(client: Any) -> None:
    kept = queue.Queue(client)
    [job] = kept.enqueue([UNIT_A], "h1", {})
    assert kept.claim(found(kept, job), "w", "one", 100, 50)
    assert kept.crash(job, "one", "OSError: first")
    assert not kept.crash(job, "two", "OSError: other")
    assert kept.reap(found(kept, job), 100, 1) == "pending"
    assert kept.claim(found(kept, job), "w", "two", 200, 150)
    assert kept.reap(found(kept, job), 200, 1) == "lost"

    first, second = found(kept, job).lease_history
    assert first["crash"] == "OSError: first"
    assert "crash" not in second


@pytest.mark.feature("lab-unit-crash-reason")
def test_the_pass_that_loses_a_unit_names_its_crash_reason(runs: Callable[..., Run]) -> None:
    run = runs({HEAD_A: pull_plan({"lint": (unit(1),)})}, retries=Policy(lost=0))
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    [grant] = run.lease(ttl_ms=100)
    assert run.engine.queue.crash(grant.job, grant.token, "OSError: gone\n  frame")

    actions = run.tick(1100)

    assert f"reaped {grant.job} lost" in actions
    assert f'crash of {grant.job}: "OSError: gone\\n  frame"' in actions


@pytest.mark.feature("lab-unit-crash-reason")
def test_a_scheduler_without_the_route_leaves_the_traceback_on_stderr(
    scheduler: str,
    jobs: queue.Queue,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delitem(lease_api.ROUTES, ("POST", "/crash"), raising=False)
    jobs.enqueue([UNIT_A], "h1", {})
    crashing = pod(scheduler, {"test": crash}, tmp_path)

    crashing.run_once()

    assert crashing.drain() == []
    logged = capsys.readouterr().err
    assert f"unit {JOB} crashed: RuntimeError('unit process crashed')\n" in logged
    assert "HTTPError" not in logged
