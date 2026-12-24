"""A scheduler that replaces another over the same records keeps the units in flight: it reaps no expired lease until
the workers that could not heartbeat meanwhile had one lease life to renew."""

import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci_lab import contract, scheduler, worker
from scripts.ci_lab.leases import ReapHold
from scripts.ci_lab.objects import LocalObjects, upload_path
from scripts.ci_lab.retry import Policy
from tests.ci_lab.test_delivery_across_a_roll import Port
from tests.ci_lab.test_scheduler import (
    ACTOR,
    HEAD_A,
    SLUG,
    Consumer,
    Expander,
    FakeKube,
    Inbox,
    Lab,
    Run,
    fake_redis,
    plan,
    unit,
)
from tests.ci_lab.test_worker import Counted, Sink, beating, finished, found, sink

__all__ = ["sink"]

TTL = scheduler.LEASE_TTL_MS
LEASED = 1000
STARTED = LEASED + TTL + 5000


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Run]:
    """Return a maker of service schedulers, each over the records, objects and ports of the one before."""
    monkeypatch.setattr(scheduler.MirrorExpander, "trusted", lambda self, repo: frozenset({ACTOR}))
    monkeypatch.setattr(scheduler.MirrorExpander, "retries", lambda self, repo: Policy())
    monkeypatch.setattr(scheduler, "worker_pods", lambda environ: FakeKube())
    environ = {
        contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: f"https://github.com/{SLUG}.git",
    }
    plans = {HEAD_A: plan({"lint": (unit(1),)})}
    state = Lab(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), Expander(plans))

    def start() -> Run:
        engine = scheduler.build(environ, state.client, state.objects, Consumer([]))
        engine.ports = scheduler.Ports(state.inbox, state.expander, state.checks, state.hotfixes, state.kube)
        engine.settings = replace(engine.settings, quiet_ms=0)
        return Run(state, engine)

    return start


def reaped(run: Run, at: int) -> list[str]:
    return [action for action in run.tick(at) if action.startswith("reaped")]


def answering(run: Run) -> Counted:
    return Counted(run.engine.queue, TTL, lambda: run.lab.now, lambda _: None, 1)


@pytest.mark.feature("lab-lease-hold-after-a-scheduler-start")
def test_a_unit_that_runs_while_the_scheduler_is_replaced_ends_with_one_verdict_and_no_requeue(
    service: Callable[[], Run], sink: Sink, tmp_path: Path
) -> None:
    first = service()
    first.push(HEAD_A)
    first.tick(LEASED)
    port = Port(answering(first), sink)
    port.open()
    ending = threading.Event()

    def running(lease: worker.Lease, _root: Path) -> worker.Finished:
        ending.wait(30)
        return finished(tmp_path, lease)

    client = worker.Client(f"http://127.0.0.1:{port.number}")
    memory = 100 * 1024**3
    pod = worker.Worker(
        client, {"static": running}, "pod-1", 1, tmp_path, wait_ms=0, heartbeat_s=0.01, memory_bytes=memory
    )
    try:
        (lease,) = pod.run_once()
        port.close()
        second = service()
        assert reaped(second, STARTED) == []
        port.lab = answering(second)
        port.open()
        assert beating(port.lab, 2)
        ending.set()
        assert pod.drain() == []
    finally:
        pod.abandoned.set()
        ending.set()
        pod.pool.shutdown()
        port.close()
    for name in ("report", "log"):
        second.lab.objects.write_once(upload_path(lease.job, name), sink.bodies[f"/{lease.job}/{name}"])

    assert reaped(second, STARTED + 1000) == []
    assert reaped(second, STARTED + 2 * TTL) == []
    record = found(second.engine.queue, lease.job)
    assert (record.outcome, record.attempts, record.lease_history) == ("passed", 0, ())
    assert second.grade(HEAD_A).conclusion == "success"
    moves = [("queued", None), ("in_progress", None), ("completed", "success")]
    assert second.lab.poster.moves(HEAD_A, "lint") == moves


@pytest.mark.feature("lab-lease-hold-after-a-scheduler-start")
def test_a_lease_that_expired_while_no_scheduler_ran_is_renewed_by_its_worker_s_next_heartbeat(
    service: Callable[[], Run],
) -> None:
    first = service()
    first.push(HEAD_A)
    first.tick(LEASED)
    (grant,) = first.lease(ttl_ms=TTL)
    second = service()

    assert reaped(second, STARTED) == []
    second.lab.now = STARTED + 10_000
    assert second.leases(TTL).heartbeat(grant.job, grant.token) == STARTED + 10_000 + TTL
    assert reaped(second, STARTED + TTL) == []


@pytest.mark.feature("lab-lease-hold-after-a-scheduler-start")
def test_a_lease_no_worker_renews_is_reaped_when_one_lease_life_after_the_start_ends(
    service: Callable[[], Run],
) -> None:
    first = service()
    first.push(HEAD_A)
    first.tick(LEASED)
    (grant,) = first.lease(ttl_ms=TTL)
    second = service()

    assert reaped(second, STARTED) == []
    assert reaped(second, STARTED + TTL - 1) == []
    assert reaped(second, STARTED + TTL) == [f"reaped {grant.job} pending"]
    (again,) = second.lease(ttl_ms=100)
    assert reaped(second, STARTED + TTL + 100) == [f"reaped {again.job} lost"]


@pytest.mark.feature("lab-lease-hold-after-a-scheduler-start")
def test_an_ended_hold_stays_ended_when_the_clock_steps_back() -> None:
    hold = ReapHold(100)
    assert [hold.over(now) for now in (-100, -1, 0, -100)] == [False, False, True, True]
    assert ReapHold().over(0)
