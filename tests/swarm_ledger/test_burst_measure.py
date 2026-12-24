"""Measures where the sixteen burst writers wait. Lives only on a measurement branch and always fails to print."""

import os
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import request_metrics
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from tests.swarm_ledger.test_server_backlog import burst_request, listening, request  # noqa: F401


def probe(folder: Path) -> str:
    wall, cpu = time.perf_counter(), time.thread_time()
    for _ in range(2_000_000):
        pass
    used, took = time.thread_time() - cpu, time.perf_counter() - wall
    waits = []
    with (folder / "probe").open("ab") as handle:
        for _ in range(16):
            handle.write(b"x" * 4096)
            handle.flush()
            started = time.perf_counter()
            os.fsync(handle.fileno())
            waits.append(time.perf_counter() - started)
    return f"loop cpu={used:.3f} wall={took:.3f} fsync max={max(waits):.4f} sum={sum(waits):.4f} load={os.getloadavg()}"


def stepped(name: str, method: Any) -> Any:
    def call(*args: Any, **kwargs: Any) -> Any:
        with request_metrics.step(name):
            return method(*args, **kwargs)

    return call


def spot(frame: Any) -> str:
    names = []
    while frame is not None and len(names) < 80:
        names.append((frame.f_code.co_filename, frame.f_code.co_name, frame.f_lineno))
        frame = frame.f_back
    if not any(name == "process_request_thread" for _, name, _ in names):
        return ""
    importing = any("importlib" in path for path, _, _ in names)
    own = next((f"{Path(p).name}:{n}:{line}" for p, n, line in names if "/scripts/" in p or "/hooks/" in p), "-")
    return f"{'IMPORT ' if importing else ''}{own} < {Path(names[0][0]).name}:{names[0][1]}"


@pytest.mark.parametrize("turn", range(8))
def test_measure(listening: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, turn: int) -> None:  # noqa: F811
    read_httpd, write_httpd, admitted, token = listening
    rows: list[tuple[Any, ...]] = []
    monkeypatch.setattr(request_metrics, "record", lambda *args: rows.append((time.perf_counter(), *args)))
    for name in ("hold_revision", "held_revisions", "apply_ops"):
        monkeypatch.setattr(SQLiteLedgerRepository, name, stepped(name, getattr(SQLiteLedgerRepository, name)))
    ports = read_httpd.server_port, write_httpd.server_port
    guards = [request(ports[0], token, "GET", f"phases/p{i + 1}/comments")[1]["revision"] for i in range(16)]
    before = probe(tmp_path)
    modules = len(sys.modules)
    start, connected = threading.Barrier(21), threading.Barrier(21)
    admitted.clear()
    spots: Counter[str] = Counter()
    done = threading.Event()

    def sample() -> None:
        while not done.wait(0.05):
            for frame in list(sys._current_frames().values()):
                if found := spot(frame):
                    spots[found] += 1

    sampler = threading.Thread(target=sample, daemon=True)
    rows.clear()
    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = [
            pool.submit(burst_request, *ports, token, i, guards[i] if i < 16 else None, start, connected)
            for i in range(20)
        ]
        start.wait(timeout=10)
        connected.wait(timeout=10)
        released, cpu = time.perf_counter(), time.process_time()
        sampler.start()
        admitted.set()
        results = [future.result(timeout=60) for future in futures]
    wall, cpu = time.perf_counter() - released, time.process_time() - cpu
    done.set()
    sampler.join()
    time.sleep(3)
    lines = [
        f"MEASURE turn={turn} modules_before={modules} loaded={len(sys.modules) - modules} {before}",
        f"MEASURE burst wall={wall:.3f} process_cpu={cpu:.3f} errors={[r for r in results if 'error' in r]}",
    ]
    for ended, method, _, took, used, lock_wait, waits in sorted(rows, key=lambda row: row[0]):
        if method == "POST":
            steps = " ".join(f"{name}={value:.3f}/{waits.step_cpu[name]:.3f}" for name, value in waits.steps.items())
            lines.append(
                f"MEASURE write end={ended - released:.3f} wall={took:.3f} cpu={used:.3f} lock={lock_wait:.3f} {steps}"
            )
    lines += [f"MEASURE spot {count} {name}" for name, count in spots.most_common(14)]
    pytest.fail("\n".join(lines), pytrace=False)
