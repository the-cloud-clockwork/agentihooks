from __future__ import annotations

import contextlib
import json
import os
import resource
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.ci_lab import lease_api, leases, queue, requirements, run_static, worker
from scripts.ci_lab.units import Unit
from tests.joined_server import joined

GIB = 1024**3


@pytest.fixture(autouse=True)
def require_complete_lease_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    original = leases.Leases.lease

    def lease(
        self: leases.Leases,
        name: str,
        slots: int,
        capabilities: frozenset[str],
        wait_ms: int,
        free_memory_bytes: int,
        memory_bytes: int,
    ) -> list[leases.Grant]:
        return original(self, name, slots, capabilities, wait_ms, free_memory_bytes, memory_bytes)

    monkeypatch.setattr(leases.Leases, "lease", lease)


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize(
    ("kind", "lent", "fitting", "charge"),
    [("stats", 7 * GIB, 1, 4 * GIB), ("mutant", 7 * GIB, 1, 4 * GIB), ("mutant", 39 * GIB // 2, 4, 4 * GIB)],
)
def test_five_mutation_units_do_not_fit_an_eight_gib_worker(kind: str, lent: int, fitting: int, charge: int) -> None:
    from tests.store_double import StoreDouble

    jobs = queue.Queue(StoreDouble())
    units = [Unit(kind=kind, key=str(index), members=("module:fn",)) for index in range(5)]
    jobs.enqueue(units, "head", {})
    lab = leases.Leases(jobs, 120_000, lambda: 0, lambda _: None, 10)
    grants = lab.lease("pod", 5, frozenset(), 0, free_memory_bytes=lent, memory_bytes=lent)
    assert [grant.memory_bytes for grant in grants] == [charge] * fitting
    for grant in grants:
        record = jobs.job(grant.job)
        assert record is not None
        assert record.requirement.memory_bytes == charge
    assert len(jobs.pending()) == 5 - fitting


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize(("kind", "charge", "remaining"), [("mutant", 4, 3), ("test", 1, 6), ("test", 4, 3)])
def test_running_units_keep_their_memory_charge_until_the_executor_ends(
    tmp_path: Path, kind: str, charge: int, remaining: int
) -> None:
    client = Mock(spec=worker.Client)
    client.lease.return_value = []
    pod = worker.Worker(client, {}, "pod", 5, tmp_path, wait_ms=0, memory_bytes=7 * GIB)
    future: Future[None] = Future()
    lease = worker.Lease("job", "token", "head", Unit(kind, "key", ()), 1, 100, memory_bytes=charge * GIB)
    pod.running[future] = lease
    try:
        pod.run_once()
        assert client.lease.call_args.kwargs["free_memory_bytes"] == remaining * GIB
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
def test_http_leases_share_one_memory_budget_across_requests(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tests.store_double import StoreDouble

    jobs = queue.Queue(StoreDouble())
    units = [Unit("static", str(index), ()) for index in range(5)]
    jobs.enqueue(units, "head", queue.charged(units))
    lab = leases.Leases(jobs, 120_000, lambda: 100, lambda _: None, 10)
    offers: list[tuple[int, int]] = []
    original = lab.lease

    def offered(
        name: str, slots: int, capabilities: frozenset[str], wait_ms: int, free_memory_bytes: int, memory_bytes: int
    ) -> list[leases.Grant]:
        offers.append((free_memory_bytes, memory_bytes))
        return original(name, slots, capabilities, wait_ms, free_memory_bytes, memory_bytes)

    def read(path: Path) -> int:
        return {"memory.max": 8 * GIB, "memory.current": GIB}.get(path.name, 0)

    gates: dict[str, threading.Event] = {}

    def held(self: worker.Worker, lease: worker.Lease) -> None:
        gates.setdefault(lease.job, threading.Event()).wait(30)

    monkeypatch.setattr(lab, "lease", offered)
    monkeypatch.setattr(requirements, "_read", read)
    monkeypatch.setattr(worker.Worker, "_unit", held)
    server = joined(lease_api.serve("127.0.0.1", 0, lab, Mock()))
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    pod: worker.Worker | None = None
    try:
        pod = worker.build(
            {"CI_LAB_SCHEDULER_URL": f"http://127.0.0.1:{server.server_address[1]}", "CI_LAB_SLOTS": "5"},
            {},
            "pod",
            16,
            5.0,
            tmp_path,
        )
        pod.wait_ms = 0
        assert pod.slots == 5
        assert pod.memory_bytes == 7 * GIB
        first = pod.run_once()
        assert len(first) == 2
        assert [lease.memory_bytes for lease in first] == [3 * GIB, 3 * GIB]
        assert pod.run_once() == []
        assert offers == [(7 * GIB, 7 * GIB), (GIB, 7 * GIB)]
        assert lab.complete(first[0].job, first[0].token, "passed")
        gates.setdefault(first[0].job, threading.Event()).set()
        future = next(future for future, lease in pod.running.items() if lease.job == first[0].job)
        future.result(timeout=10)
        assert len(pod.run_once()) == 1
        assert offers[-1] == (4 * GIB, 7 * GIB)
    finally:
        if pod is not None:
            for lease in pod.running.values():
                gates.setdefault(lease.job, threading.Event()).set()
            pod.pool.shutdown()
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize("capacity", [4 * GIB, 7 * GIB])
def test_small_units_can_fill_the_memory_a_heavy_unit_leaves(capacity: int) -> None:
    from tests.store_double import StoreDouble

    jobs = queue.Queue(StoreDouble())
    units = [Unit("static", "heavy", ()), Unit("test", "small", ()), Unit("static", "too-big", ())]
    jobs.enqueue(units, "head", queue.charged(units))
    lab = leases.Leases(jobs, 120_000, lambda: 100, lambda _: None, 10)
    grants = lab.lease("pod", 5, frozenset(), 0, 4 * GIB, capacity)
    assert [grant.unit.key for grant in grants] == ["heavy", "small"]
    assert sum(grant.memory_bytes for grant in grants) == 4 * GIB


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize(
    ("kind", "expected"), [("static", 3 * GIB), ("test", GIB), ("stats", 4 * GIB), ("mutant", 4 * GIB)]
)
def test_legacy_jobs_keep_a_positive_kind_charge(kind: str, expected: int) -> None:
    from tests.store_double import StoreDouble

    client = StoreDouble()
    jobs = queue.Queue(client)
    [identity] = jobs.enqueue([Unit(kind, "key", ())], "head", {})
    record = jobs.job(identity)
    assert record is not None
    assert record.requirement.memory_bytes == expected
    assert requirements.memory_for(kind) == expected
    client.hdel(queue._job(identity), "memory_bytes")
    legacy = jobs.job(identity)
    assert legacy is not None
    assert legacy.requirement.memory_bytes == record.requirement.memory_bytes


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize("value", [True, -1, "7", None])
def test_http_rejects_invalid_memory_offers(value: object) -> None:
    from tests.store_double import StoreDouble

    lab = leases.Leases(queue.Queue(StoreDouble()), 120_000, lambda: 0, lambda _: None, 10)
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
def test_recovery_keeps_each_attempt_start_heartbeat_expiry_and_reap(capsys: pytest.CaptureFixture[str]) -> None:
    from tests.store_double import StoreDouble

    client = StoreDouble()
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
    logged = capsys.readouterr().out
    prefix = f"ci-lab lost {identity}: lease_history="
    assert logged.startswith(prefix)
    assert json.loads(logged.removeprefix(prefix)) == history


@pytest.mark.feature("lab-worker-memory-admission")
def test_custom_memory_charge_survives_storage_and_http() -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    jobs = queue.Queue(redis)
    item = Unit("mutant", "custom", ())
    [identity] = jobs.enqueue([item], "head", {item.key: queue.Requirement(memory_bytes=4 * GIB)})
    assert redis.hget(queue._job(identity), "memory_bytes") == str(4 * GIB)
    record = jobs.job(identity)
    assert record is not None
    assert record.requirement.memory_bytes == 4 * GIB
    lab = leases.Leases(jobs, 120_000, lambda: 100, lambda _: None, 10)
    body = {
        "worker": "pod",
        "free_slots": 5,
        "capabilities": [],
        "wait_ms": 0,
        "free_memory_bytes": 7 * GIB,
        "memory_bytes": 7 * GIB,
    }
    status, reply = lease_api.respond(lab, Mock(), "POST", "/lease", json.dumps(body).encode())
    assert status == 200
    [decoded] = [worker._lease(grant) for grant in reply["leases"]]
    assert decoded.memory_bytes == 4 * GIB
    assert decoded.unit == item


@pytest.mark.feature("lab-worker-memory-admission")
def test_an_old_held_lease_without_a_charge_still_reserves_memory() -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    jobs = queue.Queue(redis)
    units = [Unit("static", str(index), ()) for index in range(4)]
    identities = jobs.enqueue(units, "head", {})
    old = jobs.job(identities[0])
    assert old is not None
    assert jobs.claim(old, "pod", "old", 1000, 100)
    redis.hdel(queue._job(old.id), "memory_bytes")
    lab = leases.Leases(jobs, 120_000, lambda: 100, lambda _: None, 10)
    assert len(lab.lease("pod", 5, frozenset(), 0, 7 * GIB, 7 * GIB)) == 1


@pytest.mark.feature("lab-worker-memory-admission")
def test_no_heartbeat_is_recorded_as_zero_when_only_expiry_is_extended() -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    jobs = queue.Queue(redis)
    [identity] = jobs.enqueue([Unit("test", "key", ())], "head", {})
    record = jobs.job(identity)
    assert record is not None
    assert jobs.claim(record, "pod", "token", 200, 100)
    assert jobs.extend(identity, "token", 250)
    assert redis.hget(queue._job(identity), "heartbeat_ms") == "0"


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize(
    ("free", "capacity", "expected"),
    [(0, 0, 200), (0, 7 * GIB, 200), (1, 7 * GIB, 200), (8 * GIB, 7 * GIB, 400), (0, -1, 400), (-1, 0, 400)],
)
def test_memory_offer_boundaries(free: int, capacity: int, expected: int) -> None:
    from tests.store_double import StoreDouble

    lab = leases.Leases(queue.Queue(StoreDouble()), 120_000, lambda: 0, lambda _: None, 10)
    body = {
        "worker": "pod",
        "free_slots": 5,
        "capabilities": [],
        "wait_ms": 0,
        "free_memory_bytes": free,
        "memory_bytes": capacity,
    }
    status, reply = lease_api.respond(lab, Mock(), "POST", "/lease", json.dumps(body).encode())
    assert status == expected
    if status == 200:
        assert reply["leases"] == []


@pytest.mark.feature("lab-worker-memory-admission")
def test_zero_memory_waits_but_a_positive_offer_reaches_the_scheduler(tmp_path: Path) -> None:
    client = Mock(spec=worker.Client)
    client.lease.return_value = []
    stopping = Mock(spec=threading.Event)
    pod = worker.Worker(client, {}, "pod", 5, tmp_path, wait_ms=0, stopping=stopping, memory_bytes=0)
    try:
        assert pod.run_once() == []
        client.lease.assert_not_called()
        stopping.wait.assert_called_once_with(worker.BACKOFF_SECONDS)
        pod.memory_bytes = 1
        assert pod.run_once() == []
        assert client.lease.call_args.kwargs["free_memory_bytes"] == 1
    finally:
        pod.pool.shutdown()


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize(("free", "held"), [(requirements.LEAST - 1, 0), (requirements.LEAST, 40)])
def test_a_worker_with_no_room_for_the_least_unit_asks_without_being_held(tmp_path: Path, free: int, held: int) -> None:
    client = Mock(spec=worker.Client)
    client.lease.return_value = []
    pod = worker.Worker(client, {}, "pod", 5, tmp_path, wait_ms=40, memory_bytes=3 * GIB + free)
    unit = Unit("static", "key", ("type-gate/hold-the-strict-type-checker",))
    pod.running[Future()] = worker.Lease("job", "token", "head", unit, 1, 100, memory_bytes=3 * GIB)
    try:
        assert pod.run_once() == []
        assert client.lease.call_args.args == ("pod", 4, pod.capabilities, held)
        assert client.lease.call_args.kwargs["free_memory_bytes"] == free
    finally:
        pod.pool.shutdown()


@pytest.mark.feature("lab-worker-memory-admission")
def test_a_full_worker_offers_all_its_memory_once_its_unit_ends(tmp_path: Path) -> None:
    client = Mock(spec=worker.Client)
    client.lease.return_value = []
    pod = worker.Worker(client, {}, "pod", 5, tmp_path, wait_ms=60_000, memory_bytes=7 * GIB // 2)
    future: Future[None] = Future()
    unit = Unit("static", "key", ("type-gate/hold-the-strict-type-checker",))
    pod.running[future] = worker.Lease("job", "token", "head", unit, 1, 100, memory_bytes=3 * GIB)
    ending = threading.Timer(0.05, future.set_result, (None,))
    ending.start()
    try:
        assert pod.run_once() == []
        client.lease.assert_not_called()
        assert pod.run_once() == []
        [asked] = client.lease.call_args_list
        assert asked.args == ("pod", 5, pod.capabilities, 60_000)
        assert asked.kwargs["free_memory_bytes"] == 7 * GIB // 2
    finally:
        ending.join()
        pod.pool.shutdown()


@pytest.mark.feature("lab-worker-memory-admission")
def test_a_zero_memory_budget_is_reported_once_and_leases_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = Mock(spec=worker.Client)
    stopping = Mock(spec=threading.Event)
    pod = worker.Worker(client, {}, "pod", 5, tmp_path, wait_ms=0, stopping=stopping, memory_bytes=0)
    try:
        assert pod.run_once() == []
        assert pod.run_once() == []
        client.lease.assert_not_called()
        lines = [line for line in capsys.readouterr().err.splitlines() if "memory budget" in line]
        assert lines == [worker.ZERO_BUDGET]
        assert "memory.max" in worker.ZERO_BUDGET
    finally:
        pod.pool.shutdown()


@pytest.mark.feature("lab-worker-memory-admission")
def test_a_one_byte_memory_budget_is_not_reported_as_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    client = Mock(spec=worker.Client)
    client.lease.return_value = []
    pod = worker.Worker(client, {}, "pod", 5, tmp_path, wait_ms=0, stopping=threading.Event(), memory_bytes=1)
    try:
        assert pod.run_once() == []
        assert worker.ZERO_BUDGET not in capsys.readouterr().err
        assert pod.told_zero_budget is False
    finally:
        pod.pool.shutdown()


@pytest.mark.feature("lab-worker-memory-admission")
def test_a_crash_retried_after_completion_keeps_its_attempt_beside_a_later_reap() -> None:
    from tests.store_double import StoreDouble

    client = StoreDouble()
    jobs = queue.Queue(client)
    [identity] = jobs.enqueue([Unit("mutant", "key", ())], "head", {})
    now = [100]
    lab = leases.Leases(jobs, 120, lambda: now[0], lambda _: None, 10)
    [first] = lab.lease("pod", 5, frozenset(), 0, 7 * GIB, 7 * GIB)
    now[0] = 150
    assert lab.heartbeat(first.job, first.token) == 270
    assert lab.complete(first.job, first.token, "crash")
    record = jobs.job(identity)
    assert record is not None
    assert jobs.retry(record)
    [second] = lab.lease("other", 5, frozenset(), 0, 7 * GIB, 7 * GIB)
    now[0] = 400
    lab.reap(now[0])
    history = json.loads(client.hget(queue._job(identity), "lease_history") or "[]")
    assert history == [
        {"leased_ms": 100, "heartbeat_ms": 150, "expires_ms": 270, "outcome": "crash", "worker": "pod"},
        {"leased_ms": 150, "heartbeat_ms": 0, "expires_ms": 270, "reaped_ms": 400, "worker": "other"},
    ]
    assert second.job == identity


ALLOCATE = (
    "import sys, time; block = bytearray(int(sys.argv[1])); block[::4096] = b'x' * len(block[::4096]); "
    "time.sleep(float(sys.argv[2]))"
)


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize(("pause", "timeout", "code"), [("0", 30.0, 0), ("30", 1.0, None)])
def test_a_process_run_measures_its_peak_resident_memory(
    tmp_path: Path, pause: str, timeout: float, code: int | None
) -> None:
    from scripts.ci_mutation import runner

    size = 256 * 1024**2
    command = [sys.executable, "-c", ALLOCATE, str(size), pause]
    result, peak = runner.measure_process(command, tmp_path, timeout, tmp_path / "log")
    assert result == code
    inherited = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    assert size <= peak <= max(4 * size, inherited)


@pytest.mark.feature("lab-worker-memory-admission")
def test_a_unit_report_carries_the_peak_of_its_sandboxed_runs_once(tmp_path: Path) -> None:
    from scripts.ci_lab import executors, sandbox

    size = max(128 * 1024**2, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)
    box = sandbox.Sandbox(tmp_path, tmp_path, sandbox.PortAllocator(20_000, 20_099, 10), {})
    fresh: list[int] = []
    thread = threading.Thread(target=lambda: fresh.append(sandbox.take_peak()))
    thread.start()
    thread.join()
    assert fresh == [0]
    sandbox.take_peak()
    large = box.run([sys.executable, "-c", ALLOCATE, str(2 * size), "0"], 30.0, net=True)
    large_peak = sandbox.take_peak()
    small = box.run([sys.executable, "-c", ALLOCATE, str(size), "0"], 30.0, net=True)
    small_peak = sandbox.take_peak()
    assert (small.code, large.code) == (0, 0)
    assert size <= small_peak < 2 * size <= large_peak
    box.run([sys.executable, "-c", ALLOCATE, str(2 * size), "0"], 30.0, net=True)
    box.run([sys.executable, "-c", ALLOCATE, str(size), "0"], 30.0, net=True)
    report = json.loads(executors._report(tmp_path, {"seconds": 1.0}).read_text())
    assert report["peak_memory_bytes"] >= 2 * size
    assert json.loads(executors._report(tmp_path, {}).read_text())["peak_memory_bytes"] == 0


@pytest.mark.feature("lab-worker-memory-admission")
def test_the_scheduler_publishes_each_kinds_last_measured_peak() -> None:
    from scripts.ci_lab import metrics

    registry = metrics.Registry()
    metrics.observe_unit(registry, "queue", "static", 1, {"seconds": 2.0, "peak_memory_bytes": GIB})
    metrics.observe_unit(registry, "queue", "static", 1, {"seconds": 2.0, "peak_memory_bytes": 0})
    metrics.observe_unit(registry, "queue", "mutant", 1, {"seconds": 2.0})
    metrics.observe_unit(registry, "queue", "stats", 1, {"seconds": 2.0, "peak_memory_bytes": 1})
    text = registry.render()
    assert 'ci_lab_unit_peak_memory_bytes{kind="stats"} 1.0' in text
    assert f'ci_lab_unit_peak_memory_bytes{{kind="static"}} {float(GIB)}' in text
    assert 'ci_lab_unit_peak_memory_bytes{kind="mutant"}' not in text


SIDE_BY_SIDE = (
    "import subprocess, sys; "
    "children = [subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2], '2']) for _ in range(2)]; "
    "sys.exit(sum(child.wait() for child in children))"
)


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
def test_a_unit_report_carries_the_memory_its_processes_held_together(tmp_path: Path) -> None:
    from scripts.ci_lab import executors, sandbox

    size = max(128 * 1024**2, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)
    box = sandbox.Sandbox(tmp_path, tmp_path, sandbox.PortAllocator(20_000, 20_099, 10), {})
    ran = box.run([sys.executable, "-c", SIDE_BY_SIDE, ALLOCATE, str(size)], 60.0, net=True)
    report = json.loads(executors._report(tmp_path, {}).read_text())
    assert ran.code == 0
    assert size <= report["peak_memory_bytes"] < 2 * size <= report["tree_peak_memory_bytes"]
    assert json.loads(executors._report(tmp_path, {}).read_text())["tree_peak_memory_bytes"] == 0


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
def test_the_tree_of_a_process_counts_its_descendants_and_its_session_and_no_other(tmp_path: Path) -> None:
    from scripts.ci_lab import sandbox

    rows = {10: (1, 10, 100), 11: (10, 10, 20), 12: (11, 99, 3), 13: (1, 10, 4), 14: (1, 14, 5000)}
    for pid, (parent, session, highest) in rows.items():
        folder = tmp_path / str(pid)
        folder.mkdir()
        (folder / "stat").write_text(f"{pid} (a) b (c) S {parent} {pid} {session} 0\n")
        (folder / "status").write_text(f"Name:\ta\nVmHWM:\t    {highest} kB\nVmRSS:\t    1 kB\n")
    ended = tmp_path / "16"
    ended.mkdir()
    (ended / "stat").write_text("16 (gone) Z 10 16 10 0\n")
    (ended / "status").write_text("Name:\tgone\nState:\tZ (zombie)\n")
    (tmp_path / "15").mkdir()
    (tmp_path / "self").mkdir()
    assert sandbox.tree_bytes(10, tmp_path) == 127 * 1024
    assert sandbox.tree_bytes(77, tmp_path) == 0


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
def test_a_peak_between_two_readings_still_counts(tmp_path: Path) -> None:
    from scripts.ci_lab import sandbox

    size = 256 * 1024**2
    freed = "import sys, time; block = b'x' * int(sys.argv[1]); del block; print('freed', flush=True); time.sleep(30)"
    with subprocess.Popen([sys.executable, "-c", freed, str(size)], stdout=subprocess.PIPE) as child:
        try:
            assert child.stdout is not None
            assert child.stdout.readline() == b"freed\n"
            assert sandbox.tree_bytes(child.pid) >= size
        finally:
            child.kill()


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
def test_the_pages_forked_children_share_count_once() -> None:
    from scripts.ci_lab import sandbox

    size = 256 * 1024**2
    forks = (
        "import os, sys, time; block = b'x' * int(sys.argv[1]); "
        "parent = all(os.fork() for _ in range(3)); "
        "os.write(1, b'.'); time.sleep(30)"
    )
    with subprocess.Popen(
        [sys.executable, "-c", forks, str(size)], stdout=subprocess.PIPE, start_new_session=True
    ) as parent:
        try:
            assert parent.stdout is not None
            assert parent.stdout.read(4) == b"...."
            assert size <= sandbox.tree_bytes(parent.pid) < 2 * size
        finally:
            os.killpg(parent.pid, signal.SIGKILL)


def _child_of(parent: int) -> bool:
    for table in Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError):
            if table.read_text().rpartition(")")[2].split()[1] == str(parent):
                return True
    return False


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
@pytest.mark.parametrize("moment", range(50))
def test_a_helper_that_has_not_started_its_program_yet_counts_no_memory_of_its_parent_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moment: int
) -> None:
    import select

    from scripts.ci_lab import sandbox

    size = 256 * 1024**2
    gate = tmp_path / "gate"
    os.mkfifo(gate)
    spawns = "\n".join(
        (
            "import ctypes, os, sys, threading",
            "blocks = [b'x' * int(sys.argv[1]), *(b'x' * 4 * 1024**2 * n for n in range(1, 8))]",
            "def grow():",
            "    while change := sys.stdin.buffer.read(1):",
            "        blocks.append(b'x' * 1024**2) if change == b'+' else blocks.pop()",
            "        print('changed', flush=True)",
            "threading.Thread(target=grow, daemon=True).start()",
            "libc = ctypes.CDLL(None)",
            "actions = ctypes.create_string_buffer(1024)",
            "assert libc.posix_spawn_file_actions_init(actions) == 0",
            "assert libc.posix_spawn_file_actions_addopen(actions, 0, os.fsencode(sys.argv[2]), os.O_RDONLY, 0) == 0",
            "argv = (ctypes.c_char_p * 2)(b'true', None)",
            "env = (ctypes.c_char_p * 1)(None)",
            "assert libc.posix_spawn(ctypes.byref(ctypes.c_int()), b'/bin/true', actions, None, argv, env) == 0",
        )
    )
    with subprocess.Popen(
        [sys.executable, "-c", spawns, str(size), str(gate)],
        start_new_session=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as parent:
        try:
            deadline = time.monotonic() + 30
            while not _child_of(parent.pid) and time.monotonic() < deadline:
                time.sleep(0.01)
            assert _child_of(parent.pid)
            held = sandbox._held
            readings = []

            def before_change(process: Path) -> tuple[int, sandbox._Memory]:
                value = held(process)
                readings.append((process.name, value))
                assert parent.stdin is not None and parent.stdout is not None
                parent.stdin.write(b"+" if moment % 2 else b"-")
                parent.stdin.flush()
                assert select.select([parent.stdout], [], [], 30)[0]
                assert parent.stdout.readline() == b"changed\n"
                return value

            monkeypatch.setattr(sandbox, "_held", before_change)
            measured = sandbox.tree_bytes(parent.pid)
            assert size <= measured < 2 * size, (moment, measured, readings)
        finally:
            os.killpg(parent.pid, signal.SIGKILL)


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
@pytest.mark.parametrize("child", ["a forked copy with its own memory", "a helper that started its program"])
def test_a_real_overrun_in_independent_children_still_counts(child: str) -> None:
    from scripts.ci_lab import sandbox

    size = 256 * 1024**2
    program = {
        "a forked copy with its own memory": (
            "import os, sys, time; child = os.fork(); "
            "block = b'x' * (int(sys.argv[1]) + (1024**2 if child == 0 else 0)); "
            "os.write(1, b'.'); time.sleep(30)"
        ),
        "a helper that started its program": (
            "import os, subprocess, sys, time; block = b'x' * int(sys.argv[1]); "
            'held = \'import os, sys, time; block = b"x" * int(sys.argv[1]); os.write(1, b"."); time.sleep(30)\'; '
            "subprocess.Popen([sys.executable, '-c', held, sys.argv[1]]); "
            "os.write(1, b'.'); time.sleep(30)"
        ),
    }[child]
    with subprocess.Popen(
        [sys.executable, "-c", program, str(size)], stdout=subprocess.PIPE, start_new_session=True
    ) as parent:
        try:
            assert parent.stdout is not None
            assert parent.stdout.read(2) == b".."
            assert sandbox.tree_bytes(parent.pid) >= 2 * size
        finally:
            os.killpg(parent.pid, signal.SIGKILL)


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
def test_a_child_that_ends_between_two_readings_still_counts_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_lab import sandbox

    for pid, parent in ((10, 1), (11, 10)):
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "stat").write_text(f"{pid} (a) S {parent} 10 10 0\n")
    ended = (0, sandbox._Memory(0, 0, 0))
    figures = {
        "10": [(300, sandbox._Memory(300, 300, 300))] * 2,
        "11": [(500, sandbox._Memory(500, 500, 500))] * 2 + [ended],
    }
    monkeypatch.setattr(sandbox, "_held", lambda process: figures[process.name].pop(0))
    assert sandbox.tree_bytes(10, tmp_path) == 800
    assert figures == {"10": [], "11": []}


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
def test_a_small_unit_does_not_report_the_memory_this_process_once_held(tmp_path: Path) -> None:
    from scripts.ci_lab import executors, sandbox

    own = sandbox._sizes(Path("/proc/self/status"))["VmHWM"]
    box = sandbox.Sandbox(tmp_path, tmp_path, sandbox.PortAllocator(20_000, 20_099, 10), {})
    sandbox.take_peak()
    ran = box.run(["sleep", "0.3"], 30.0, net=True)
    report = json.loads(executors._report(tmp_path, {}).read_text())
    assert ran.code == 0
    assert 0 < report["peak_memory_bytes"] <= report["tree_peak_memory_bytes"] < own // 2


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
def test_a_unit_that_ended_before_any_reading_keeps_the_figure_of_its_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.ci_lab import executors, sandbox

    monkeypatch.setattr(sandbox, "_watch", lambda _: None)
    box = sandbox.Sandbox(tmp_path, tmp_path, sandbox.PortAllocator(20_000, 20_099, 10), {})
    sandbox.take_peak()
    box.run(["true"], 30.0, net=True)
    report = json.loads(executors._report(tmp_path, {}).read_text())
    assert 0 < report["peak_memory_bytes"] == report["tree_peak_memory_bytes"]


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
def test_a_process_counts_its_share_and_what_it_once_held_above_its_present_memory(tmp_path: Path) -> None:
    from scripts.ci_lab import sandbox

    for pid, share in ((10, "Rss: 60 kB\nPss: 25 kB\nPss_Anon: 9 kB\n"), (11, "Rss: 60 kB\n")):
        folder = tmp_path / str(pid)
        folder.mkdir()
        (folder / "stat").write_text(f"{pid} (a) S 1 10 10 0\n")
        (folder / "status").write_text("Name:\ta kB\nVmHWM:\t    100 kB\nVmRSS:\t    60 kB\n")
        (folder / "smaps_rollup").write_text(share)
    assert sandbox.tree_bytes(10, tmp_path) == (25 + 40 + 100) * 1024


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
def test_the_scheduler_publishes_the_highest_memory_of_each_job_and_how_many_units_it_read() -> None:
    from scripts.ci_lab import metrics

    registry = metrics.Registry()
    for job, held in (("semgrep", 2 * GIB), ("semgrep", GIB), ("test-count", GIB), ("lint", 0)):
        report = {"seconds": 1.0, "tree_peak_memory_bytes": held}
        metrics.observe_unit(registry, "queue", "static", 1, report, job)
    text = registry.render()
    assert f'ci_lab_job_memory_high_bytes{{kind="static",job="semgrep"}} {float(2 * GIB)}' in text
    assert f'ci_lab_job_memory_high_bytes{{kind="static",job="test-count"}} {float(GIB)}' in text
    assert 'ci_lab_job_memory_readings_total{kind="static",job="semgrep"} 2.0' in text
    assert 'job="lint"' not in text


@pytest.mark.feature("lab-worker-memory-admission")
def test_cgroup_scalar_boundaries_and_missing_usage(tmp_path: Path) -> None:
    limit = tmp_path / "memory.max"
    current = tmp_path / "memory.current"
    limit.write_text(str(8 * GIB))
    assert requirements.budget(tmp_path) == 0
    current.write_text("1")
    assert requirements.budget(tmp_path) == 8 * GIB - requirements.OVERHEAD
    for value in (0, -1, 2**60, 2**63 - 4096):
        limit.write_text(str(value))
        assert requirements._read(limit) == 0
        assert requirements.budget(tmp_path) == 0
    limit.write_text("1")
    assert requirements._read(limit) == 1
    assert requirements.memory_for("future-kind") == 4 * GIB


@pytest.mark.feature("lab-worker-memory-admission")
@pytest.mark.parametrize("env", [{}, {"BASH_ENV": ".github/scripts/semgrep-concurrency.sh", "CI_LAB_UNIT_SLOTS": "16"}])
def test_static_sandbox_uses_lease_slots_and_trusted_startup_code(tmp_path: Path, env: dict[str, str]) -> None:
    settings = run_static.Settings(tmp_path, tmp_path / "venv", Mock(), {}, 60, slots=2)
    trees = (tmp_path / "head", tmp_path / "base", tmp_path / "grader")
    box = run_static._sandbox(settings, trees, tmp_path, env)
    assert box.whitelist["CI_LAB_UNIT_SLOTS"] == "2"
    if env:
        assert box.whitelist["BASH_ENV"] == str(trees[2] / ".github/scripts/semgrep-concurrency.sh")
    else:
        assert "BASH_ENV" not in box.whitelist
