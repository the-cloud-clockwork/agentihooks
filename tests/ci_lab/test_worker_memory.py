from __future__ import annotations

from concurrent.futures import Future
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import fakeredis
import pytest

from scripts.ci_lab import leases, queue, worker
from scripts.ci_lab.units import Unit

GIB = 1024**3


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize("kind", ["stats", "mutant"])
def test_five_mutation_units_do_not_fit_an_eight_gib_worker(kind: str) -> None:
    jobs = queue.Queue(fakeredis.FakeRedis(decode_responses=True))
    units = [Unit(kind=kind, key=str(index), members=("module:fn",)) for index in range(5)]
    jobs.enqueue(units, "head", {})
    lab = cast(Any, leases.Leases(jobs, 120_000, lambda: 0, lambda _: None, 10))
    grants = lab.lease("pod", 5, frozenset(), 0, free_memory_bytes=7 * GIB)
    assert len(grants) == 2
    assert sum(grant.memory_bytes for grant in grants) == 6 * GIB
    for grant in grants:
        record = jobs.job(grant.job)
        assert record is not None
        assert cast(Any, record.requirement).memory_bytes == 3 * GIB
    assert len(jobs.pending()) == 3


@pytest.mark.feature("lab-worker-memory-admission")
def test_running_units_keep_their_memory_charge_until_the_executor_ends(tmp_path: Path) -> None:
    client = Mock(spec=worker.Client)
    client.lease.return_value = []
    pod = cast(Any, worker.Worker)(client, {}, "pod", 5, tmp_path, wait_ms=0, memory_bytes=7 * GIB)
    future: Future[None] = Future()
    lease = cast(Any, worker.Lease)("job", "token", "head", Unit("mutant", "key", ()), 1, 100, memory_bytes=3 * GIB)
    pod.running[future] = lease
    try:
        pod.run_once()
        assert client.lease.call_args.kwargs["free_memory_bytes"] == 4 * GIB
        future.set_result(None)
        pod.run_once()
        assert client.lease.call_args.kwargs["free_memory_bytes"] == 7 * GIB
        assert pod.slots == 5
    finally:
        pod.pool.shutdown()
