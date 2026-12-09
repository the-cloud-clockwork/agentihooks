from __future__ import annotations

import json
import threading
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.ci_lab import lease_api, leases, queue, requirements, worker
from scripts.ci_lab.units import Unit

GIB = 1024**3


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize("kind", ["stats", "mutant"])
def test_five_mutation_units_do_not_fit_an_eight_gib_worker(kind: str) -> None:
    import fakeredis

    jobs = queue.Queue(fakeredis.FakeRedis(decode_responses=True))
    units = [Unit(kind=kind, key=str(index), members=("module:fn",)) for index in range(5)]
    jobs.enqueue(units, "head", {})
    lab = leases.Leases(jobs, 120_000, lambda: 0, lambda _: None, 10)
    grants = lab.lease("pod", 5, frozenset(), 0, free_memory_bytes=7 * GIB)
    assert len(grants) == 2
    assert sum(grant.memory_bytes for grant in grants) == 6 * GIB
    for grant in grants:
        record = jobs.job(grant.job)
        assert record is not None
        assert record.requirement.memory_bytes == 3 * GIB
    assert len(jobs.pending()) == 3


@pytest.mark.feature("lab-worker-memory-admission")
def test_running_units_keep_their_memory_charge_until_the_executor_ends(tmp_path: Path) -> None:
    client = Mock(spec=worker.Client)
    client.lease.return_value = []
    pod = worker.Worker(client, {}, "pod", 5, tmp_path, wait_ms=0, memory_bytes=7 * GIB)
    future: Future[None] = Future()
    lease = worker.Lease("job", "token", "head", Unit("mutant", "key", ()), 1, 100, memory_bytes=3 * GIB)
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


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize(
    "names", [("memory.max", "memory.current"), ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes")]
)
def test_cgroup_budget_reserves_worker_usage_and_overhead(tmp_path: Path, names: tuple[str, str]) -> None:
    limit, current = (tmp_path / name for name in names)
    limit.parent.mkdir(parents=True, exist_ok=True)
    limit.write_text(str(8 * GIB))
    current.write_text(str(GIB))
    assert requirements.budget(tmp_path) == 7 * GIB
    current.write_text(str(GIB // 4))
    assert requirements.budget(tmp_path) == 8 * GIB - requirements.OVERHEAD
    current.write_text(str(9 * GIB))
    assert requirements.budget(tmp_path) == 0


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize("value", ["max", "", "invalid", "0", "-1", str(2**63 - 4096)])
def test_missing_or_unlimited_cgroup_never_uses_host_memory(tmp_path: Path, value: str) -> None:
    assert requirements.budget(tmp_path) == 0
    (tmp_path / "memory.max").write_text(value)
    (tmp_path / "memory.current").write_text(str(GIB))
    assert requirements.budget(tmp_path) == 0


@pytest.mark.feature("lab-worker-memory-admission")
def test_worker_startup_reads_its_cgroup_budget(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    reads: list[Path] = []

    def read(path: Path) -> int:
        reads.append(path)
        return 8 * GIB if path.name == "memory.max" else GIB

    monkeypatch.setattr(requirements, "_read", read)
    pod = worker.Worker(Mock(spec=worker.Client), {}, "pod", 5, tmp_path)
    try:
        assert pod.memory_bytes == 7 * GIB
        assert [path.name for path in reads] == ["memory.max", "memory.current"]
    finally:
        pod.pool.shutdown()


@pytest.mark.feature("lab-worker-memory-admission")
def test_http_leases_share_one_memory_budget_across_requests() -> None:
    import fakeredis

    jobs = queue.Queue(fakeredis.FakeRedis(decode_responses=True))
    units = [Unit("mutant", str(index), ()) for index in range(5)]
    jobs.enqueue(units, "head", queue.charged(units))
    lab = leases.Leases(jobs, 120_000, lambda: 100, lambda _: None, 10)
    server = lease_api.serve("127.0.0.1", 0, lab, Mock())
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        client = worker.Client(f"http://127.0.0.1:{server.server_address[1]}")
        first = client.lease("pod", 5, frozenset(), 0, 7 * GIB, 7 * GIB)
        assert len(first) == 2
        assert [lease.memory_bytes for lease in first] == [3 * GIB, 3 * GIB]
        assert client.lease("pod", 5, frozenset(), 0, 7 * GIB, 7 * GIB) == []
        assert lab.complete(first[0].job, first[0].token, "passed")
        assert len(client.lease("pod", 4, frozenset(), 0, 4 * GIB, 7 * GIB)) == 1
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.feature("lab-worker-memory-admission")
def test_small_units_can_fill_the_memory_a_heavy_unit_leaves() -> None:
    import fakeredis

    jobs = queue.Queue(fakeredis.FakeRedis(decode_responses=True))
    units = [Unit("mutant", "heavy", ()), Unit("test", "small", ()), Unit("mutant", "too-big", ())]
    jobs.enqueue(units, "head", queue.charged(units))
    lab = leases.Leases(jobs, 120_000, lambda: 100, lambda _: None, 10)
    grants = lab.lease("pod", 5, frozenset(), 0, 4 * GIB, 4 * GIB)
    assert [grant.unit.key for grant in grants] == ["heavy", "small"]
    assert sum(grant.memory_bytes for grant in grants) == 4 * GIB


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize("kind", ["static", "test", "stats", "mutant"])
def test_legacy_jobs_keep_a_positive_kind_charge(kind: str) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    jobs = queue.Queue(client)
    [identity] = jobs.enqueue([Unit(kind, "key", ())], "head", {})
    record = jobs.job(identity)
    assert record is not None
    assert record.requirement.memory_bytes == requirements.memory_for(kind) > 0
    client.hdel(queue._job(identity), "memory_bytes")
    legacy = jobs.job(identity)
    assert legacy is not None
    assert legacy.requirement.memory_bytes == record.requirement.memory_bytes


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize("value", [True, -1, "7", None])
def test_http_rejects_invalid_memory_offers(value: object) -> None:
    import fakeredis

    lab = leases.Leases(queue.Queue(fakeredis.FakeRedis(decode_responses=True)), 120_000, lambda: 0, lambda _: None, 10)
    body = {
        "worker": "pod",
        "free_slots": 5,
        "capabilities": [],
        "wait_ms": 0,
        "free_memory_bytes": value,
        "memory_bytes": 7 * GIB,
    }
    status, _ = lease_api.respond(lab, Mock(), "POST", "/lease", json.dumps(body).encode())
    assert status == 400


@pytest.mark.feature("lab-worker-memory-admission")
def test_recovery_keeps_each_attempt_start_heartbeat_expiry_and_reap() -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    jobs = queue.Queue(client)
    [identity] = jobs.enqueue([Unit("mutant", "key", ())], "head", {})
    now = [100]
    lab = leases.Leases(jobs, 120, lambda: now[0], lambda _: None, 10)
    [first] = lab.lease("pod", 5, frozenset(), 0, 7 * GIB, 7 * GIB)
    now[0] = 150
    assert lab.heartbeat(first.job, first.token) == 270
    now[0] = 300
    lab.reap(now[0])
    history = json.loads(client.hget(queue._job(identity), "lease_history") or "[]")
    assert history == [{"leased_ms": 100, "heartbeat_ms": 150, "expires_ms": 270, "reaped_ms": 300, "worker": "pod"}]
    [second] = lab.lease("pod", 5, frozenset(), 0, 7 * GIB, 7 * GIB)
    now[0] = 350
    assert lab.heartbeat(second.job, second.token) == 470
    now[0] = 500
    lab.reap(now[0])
    history = json.loads(client.hget(queue._job(identity), "lease_history") or "[]")
    assert history == [
        {"leased_ms": 100, "heartbeat_ms": 150, "expires_ms": 270, "reaped_ms": 300, "worker": "pod"},
        {"leased_ms": 300, "heartbeat_ms": 350, "expires_ms": 470, "reaped_ms": 500, "worker": "pod"},
    ]
    record = jobs.job(identity)
    assert record is not None
    assert record.state == "lost"
    assert record.lease_history == tuple(history)
