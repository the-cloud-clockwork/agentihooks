from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_lab import metrics, queue
from scripts.ci_lab.units import Unit
from tests.ci_lab.test_scheduler import Run
from tests.ci_lab.test_scheduler import lab as lab
from tests.store_double import StoreDouble


def unit() -> Unit:
    return Unit(kind="test", key="a", members=("tests/a.py::test_a",))


def found(jobs: queue.Queue, job: str) -> queue.Job:
    record = jobs.job(job)
    assert record is not None
    return record


@pytest.mark.feature("lab-real-queue-wait")
def test_queue_entry_survives_a_duplicate_and_a_more_urgent_rank() -> None:
    jobs = queue.Queue(StoreDouble())
    with patch("scripts.ci_lab.queue.time.time", return_value=1000):
        [job] = jobs.enqueue([unit()], "h", {}, rank=3)
    with patch("scripts.ci_lab.queue.time.time", return_value=1002):
        jobs.enqueue([unit()], "h", {}, rank=0)
    assert found(jobs, job).enqueued_ms == 1000000
    assert found(jobs, job).rank == 0


@pytest.mark.feature("lab-real-queue-wait")
def test_only_the_first_successful_claim_records_the_real_wait() -> None:
    seen: list[tuple[int, str, float]] = []
    jobs = queue.Queue(StoreDouble(), observed_wait=lambda *args: seen.append(args))
    with patch("scripts.ci_lab.queue.time.time", return_value=1000):
        [job] = jobs.enqueue([unit()], "h", {}, rank=3)
    pending = found(jobs, job)
    assert jobs.claim(pending, "worker", "lease", 1010000, 1003000)
    assert not jobs.claim(pending, "other", "other", 1010000, 1004000)
    assert seen == [(3, "test", 3.0)]
    assert jobs.finish(found(jobs, job), "lease", "failed")
    assert jobs.retry(found(jobs, job))
    assert jobs.claim(found(jobs, job), "worker", "retry", 1020000, 1009000)
    assert seen == [(3, "test", 3.0)]


@pytest.mark.feature("lab-real-queue-wait")
def test_legacy_unknown_entry_is_not_a_zero_or_epoch_wait() -> None:
    client = StoreDouble()
    seen: list[Any] = []
    jobs = queue.Queue(client, observed_wait=lambda *args: seen.append(args))
    [job] = jobs.enqueue([unit()], "h", {})
    client.hdel(f"agentihooks-ci:queue:job:{job}", "enqueued_ms")
    assert found(jobs, job).enqueued_ms is None
    assert jobs.claim(found(jobs, job), "worker", "lease", 1010000, 1003000)
    assert seen == []


@pytest.mark.feature("lab-real-queue-wait")
def test_observed_wait_counters_keep_every_claim_between_scrapes() -> None:
    registry = metrics.Registry()
    metrics.observe_wait(registry, 3, "test", 3.0)
    metrics.observe_wait(registry, 3, "test", 1201.0)
    text = registry.render()
    assert 'ci_lab_unit_waits_total{class="promotion",kind="test"} 2.0' in text
    assert 'ci_lab_unit_wait_seconds_total{class="promotion",kind="test"} 1204.0' in text
    assert 'ci_lab_unit_wait_seconds_bucket{class="promotion",kind="test",le="1200"} 1.0' in text
    assert 'ci_lab_unit_wait_seconds_bucket{class="promotion",kind="test",le="+Inf"} 2.0' in text
    assert "# TYPE ci_lab_unit_wait_seconds_bucket counter\n" in text
    assert "# TYPE ci_lab_queue_wait_seconds gauge\n" in text


@pytest.mark.feature("lab-real-queue-wait")
def test_observed_wait_uses_only_bounded_rank_and_kind_labels() -> None:
    registry = metrics.Registry()
    metrics.observe_wait(registry, 99, "test", 1.0)
    assert 'ci_lab_unit_waits_total{class="unranked",kind="test"} 1.0' in registry.render()


@pytest.mark.feature("lab-real-queue-wait")
def test_scheduler_claims_feed_its_served_registry(lab: Callable[..., Run]) -> None:
    run = lab({})
    with patch("scripts.ci_lab.queue.time.time", return_value=1000):
        [job] = run.engine.queue.enqueue([unit()], "h", {}, rank=3)
    assert run.engine.queue.claim(found(run.engine.queue, job), "worker", "lease", 1010000, 1003000)
    assert 'ci_lab_unit_waits_total{class="promotion",kind="test"} 1.0' in run.engine.registry.render()


@pytest.mark.feature("lab-real-queue-wait")
def test_a_clock_that_moved_backwards_adds_no_invented_wait() -> None:
    seen: list[tuple[int, str, float]] = []
    jobs = queue.Queue(StoreDouble(), observed_wait=lambda *args: seen.append(args))
    with patch("scripts.ci_lab.queue.time.time", return_value=1000):
        [job] = jobs.enqueue([unit()], "h", {})
    assert jobs.claim(found(jobs, job), "worker", "lease", 1010000, 999000)
    assert seen == []
