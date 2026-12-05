import json
import threading
import tracemalloc
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import ledger_server
from scripts.swarm_ledger.api import task_list
from tests.swarm_ledger.test_task_list_memory import SLUG, TASKS, store

pytestmark = pytest.mark.unit

READERS = 17
SECTIONS = ("meta", "marks", "phase_status")


@pytest.mark.feature("ledger-section-reads")
def test_warm_concurrent_section_reads_of_a_large_ledger_peak_under_half_a_task_dump(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

    repository = SQLiteLedgerRepository(store(tmp_path, TASKS))
    monkeypatch.setattr(ledger_server, "repository", repository)
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    monkeypatch.setattr(ledger_server, "SUMMARY_BUILDS", {})
    monkeypatch.setattr(task_list, "HELD", {})
    monkeypatch.setattr(ledger_server, "doctor_holds", lambda slug: ("", False))
    monkeypatch.setattr(ledger_server.core, "now_ms", lambda: 1)
    warm = {name: ledger_server.ledger_section(SLUG, name) for name in SECTIONS}
    rows = task_list.rows(repository, SLUG)[2]
    dump = len(json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
    barrier = threading.Barrier(READERS * len(SECTIONS))
    results: list[tuple[str, Any]] = []
    failures: list[BaseException] = []

    def reader(name: str) -> None:
        try:
            barrier.wait()
            results.append((name, ledger_server.ledger_section(SLUG, name)))
        except Exception as exc:
            failures.append(exc)

    threads = [threading.Thread(target=reader, args=(name,)) for name in SECTIONS for _ in range(READERS)]
    tracemalloc.start()
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert not failures, failures[0]
    assert len(results) == READERS * len(SECTIONS)
    assert all(result == warm[name] for name, result in results)
    assert peak < dump // 2, f"{len(results)} warm section reads peaked at {peak} bytes; one task rows dump is {dump}"
