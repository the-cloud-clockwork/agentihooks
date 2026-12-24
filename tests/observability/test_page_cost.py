"""Measures what the paging test costs on the runner's disk and in memory; proof branch only, always fails to print."""

import os
import resource
import time
from pathlib import Path

import pytest

from tests.observability import test_trace_paging as paging
from tests.observability.test_trace_paging import quiet  # noqa: F401


@pytest.mark.timeout(60)
@pytest.mark.parametrize("where", ["disk", "memory"])
def test_cost(tmp_path: Path, memory_path: Path, monkeypatch: pytest.MonkeyPatch, quiet: None, where: str) -> None:  # noqa: F811
    waits: list[float] = []
    real, export = os.fsync, paging.agent_trace.export_session
    flushes: list[float] = []

    def fsync(descriptor: int) -> None:
        started = time.perf_counter()
        real(descriptor)
        waits.append(time.perf_counter() - started)

    def flush(*args: object) -> None:
        started = time.thread_time()
        export(*args)
        flushes.append(time.thread_time() - started)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(paging.agent_trace, "export_session", flush)
    wall, cpu = time.perf_counter(), time.process_time()
    paging.test_repeated_streamed_generations_page_without_lost_or_doubled_observations(
        tmp_path if where == "disk" else memory_path, monkeypatch, None
    )
    pytest.fail(
        f"MEASURE {where} wall={time.perf_counter() - wall:.2f} cpu={time.process_time() - cpu:.2f} "
        f"flushes={len(flushes)} cpu_first={flushes[1]:.4f} cpu_last={flushes[-1]:.4f} cpu_max={max(flushes):.4f} "
        f"fsyncs={len(waits)} fsync_s={sum(waits):.2f} fsync_max={max(waits):.4f} "
        f"maxrss_mb={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}",
        pytrace=False,
    )
