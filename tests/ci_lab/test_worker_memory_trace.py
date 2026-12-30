import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.ci_lab import executors, sandbox, worker
from scripts.ci_lab.units import Unit

PREFIX = "ci-lab worker memory "
MIB = 1024**2


def _lease(key: str) -> worker.Lease:
    return worker.Lease(f"head:test:{key}", "lease-canary", "head", Unit("test", key, ("test_a",)), 1, 10**12)


@contextmanager
def _pod(
    root: Path, executor: worker.Executor, batches: list[list[worker.Lease]]
) -> Generator[tuple[worker.Worker, dict[str, Any]]]:
    client = Mock(spec=worker.Client)
    client.lease.side_effect = batches
    client.heartbeat.return_value = 10**12
    reports: dict[str, Any] = {}

    def address(job: str, token: str, name: str) -> str:
        return f"https://storage.invalid/{job}/{name}"

    def put(url: str, path: Path) -> None:
        if url.endswith("/report"):
            reports[url] = json.loads(path.read_text())

    client.upload_url.side_effect = address
    client.put.side_effect = put
    pod = worker.Worker(client, {"test": executor}, "pod-memory-proof", 1, root, wait_ms=0, memory_bytes=16 * 1024**3)
    try:
        yield pod, reports
    finally:
        pod.pool.shutdown(wait=True)


def _events(output: str) -> list[dict[str, Any]]:
    return [json.loads(line[len(PREFIX) :]) for line in output.splitlines() if line.startswith(PREFIX)]


@pytest.mark.feature("lab-worker-process-memory-trace")
def test_two_delivered_small_units_name_one_worker_process_without_inheriting_its_peak(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(lease: worker.Lease, root: Path) -> worker.Finished:
        sandbox.take_peak()
        box = sandbox.Sandbox(root, root, sandbox.PortAllocator(20_000, 20_099, 10), {})
        result = box.run(["sleep", "0.3"], 30.0, net=True)
        assert result.code == 0
        return worker.Finished("passed", executors._report(root, {"payload": "payload-canary"}), result.log)

    with _pod(tmp_path, run, [[_lease("first")], [_lease("second")]]) as (pod, reports):
        for _ in range(2):
            assert len(pod.run_once()) == 1
            assert pod.drain() == []
        assert len(reports) == 2
        first, second = [record["worker_process"] for record in reports.values()]
        assert (first["worker"], first["pid"], first["trace_started_ns"]) == (
            second["worker"],
            second["pid"],
            second["trace_started_ns"],
        )
        assert first["worker"] == "pod-memory-proof"
        for record in reports.values():
            assert 0 < record["peak_memory_bytes"] <= record["tree_peak_memory_bytes"]
            assert record["tree_peak_memory_bytes"] < record["worker_process"]["high_water_bytes"] // 2
    output = capsys.readouterr().err
    events = _events(output)
    assert {event["job"] for event in events} == {"head:test:first", "head:test:second"}
    assert {event["process"]["trace_started_ns"] for event in events} == {first["trace_started_ns"]}
    assert events[-1]["active"] == []
    assert all(value not in output for value in ("lease-canary", "payload-canary", "storage.invalid"))


@pytest.mark.feature("lab-worker-process-memory-trace")
def test_a_worker_only_allocation_is_visible_in_its_named_stage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_lab import worker_memory

    held: list[bytearray] = []

    def build(tree: Path, base: str, head: str) -> list[str]:
        held.append(bytearray(96 * MIB))
        held[-1][-1] = 1
        return []

    monkeypatch.setattr(executors, "_trampolined", build)
    monkeypatch.setattr(executors, "_rewritten", Mock(return_value={}))
    trampolines = executors.Trampolines()
    with worker_memory.unit("pod", "allocation", "stats"):
        trampolines.put(tmp_path, "base", "head")
        trampolines.put(tmp_path, "base", "head")
    all_events = _events(capsys.readouterr().err)
    events = [event for event in all_events if event["stage"] == "trampolines"]
    assert [event["event"] for event in events] == ["start", "end"]
    assert events[1]["memory"]["rss_bytes"] >= events[0]["memory"]["rss_bytes"] + 64 * MIB
    assert events[1]["memory"]["high_water_bytes"] >= events[1]["memory"]["rss_bytes"]
    assert events[0]["span"] == events[1]["span"]
    assert [event["event"] for event in all_events if event["stage"] == "trampoline-copy"] == ["start", "end"]


@pytest.mark.feature("lab-worker-process-memory-trace")
def test_concurrent_stages_remain_visible_and_an_exception_clears_its_unit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.ci_lab import worker_memory

    meet = threading.Barrier(2, timeout=10)

    def run(job: str, stage: str) -> None:
        with worker_memory.unit("pod", job, "test"):
            with worker_memory.stage(stage):
                meet.wait()
                meet.wait()

    with pytest.raises(ValueError, match="exception-canary"):
        with worker_memory.unit("pod", "failed", "test"):
            with worker_memory.stage("bundle"):
                raise ValueError("exception-canary")
    threads = [threading.Thread(target=run, args=pair) for pair in (("one", "bundle"), ("two", "trampolines"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
        assert not thread.is_alive()
    output = capsys.readouterr().err
    events = _events(output)
    assert any({active["job"] for active in event["active"]} == {"one", "two"} for event in events)
    assert events[-1]["active"] == []
    assert all(active["job"] != "failed" for event in events if event["job"] != "failed" for active in event["active"])
    assert "exception-canary" not in output
    assert worker_memory.report() == {}


@pytest.mark.parametrize("status", ["", "VmRSS: bad kB\nVmHWM: 20 kB", "VmRSS: 10 kB", "VmRSS: -1 kB\nVmHWM: 20 kB"])
@pytest.mark.feature("lab-worker-process-memory-trace")
def test_missing_or_malformed_process_readings_stay_unknown(status: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_lab import worker_memory

    monkeypatch.setattr(Path, "read_text", Mock(return_value=status))
    assert worker_memory.read() is None


@pytest.mark.feature("lab-worker-process-memory-trace")
def test_unknown_readings_and_a_closed_log_do_not_change_the_unit_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.ci_lab import worker_memory

    monkeypatch.setattr(worker_memory, "read", Mock(return_value=None))
    monkeypatch.setattr("sys.stderr", Mock(write=Mock(side_effect=OSError("log unavailable"))))
    with worker_memory.unit("pod", "unknown", "test"):
        with worker_memory.stage("bundle"):
            assert worker_memory.report()["worker_process"]["rss_bytes"] is None
    with pytest.raises(RuntimeError, match="original failure"):
        with worker_memory.unit("pod", "failed", "test"):
            raise RuntimeError("original failure")
    assert worker_memory.report() == {}
