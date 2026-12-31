import gc
import json
import sys
import tracemalloc
import warnings
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import warm_writer
from scripts.swarm_ledger.new_ledger import build_doc
from scripts.swarm_ledger.repository import host_entries
from scripts.swarm_ledger.repository.sqlite import DATABASE, SQLiteLedgerRepository


def document() -> dict[str, Any]:
    state = build_doc({"title": "Writer memory replay"})
    state["_meta"] = {"rev": 1, "updated_at": 1, "applied": []}
    state["tasks"] = [
        {
            "id": f"t{index}",
            "title": f"Task {index}",
            "state": "open",
            "lane": "eng",
            "description": f"Request {index}: " + "saved evidence " * 24,
            "comments": [{"id": f"c{index}", "text": "measured reply " * 24}],
        }
        for index in range(30)
    ]
    state["chat"] = [
        {"id": f"m{index}", "text": f"Message {index}: " + "retained conversation " * 20} for index in range(100)
    ]
    return state


def reachable(value: object, seen: set[int]) -> int:
    identity = id(value)
    if identity in seen:
        return 0
    seen.add(identity)
    size = sys.getsizeof(value)
    if isinstance(value, Mapping):
        size += sum(reachable(key, seen) + reachable(item, seen) for key, item in value.items())
    elif isinstance(value, (tuple, list, set, frozenset)):
        size += sum(reachable(item, seen) for item in value)
    if is_dataclass(value) and not isinstance(value, type):
        size += sum(reachable(getattr(value, field.name), seen) for field in fields(value))
    if hasattr(value, "__dict__"):
        size += reachable(vars(value), seen)
    return size


def resident() -> int:
    status = Path("/proc/self/status")
    if not status.exists():
        return 0
    return next(int(line.split()[1]) * 1024 for line in status.read_text().splitlines() if line.startswith("VmRSS:"))


@pytest.mark.feature("ledger-writer-start-memory")
def test_saved_writer_memory_names_the_retained_roots(tmp_path: Path) -> None:
    copies = host_entries.Copies(tmp_path / "entries", "memory-replay")
    database = tmp_path / DATABASE
    repository = SQLiteLedgerRepository(database)
    repository.copies = copies
    for index in range(4):
        repository.import_document(f"memory-{index}", document())
        repository.current(f"memory-{index}")
    repository.forget()
    gc.collect()
    saved = sum(file.stat().st_size for file in copies.held.iterdir() if file.is_file())
    assert saved > 0
    with repository.snapshot() as snapshot:
        assert snapshot is not None and len(snapshot.slugs()) == 4
    reports: list[dict[str, Any]] = []
    tracemalloc.start()
    try:
        for phase in ("saved", "loaded", "prepared"):
            if phase == "loaded":
                for index in range(4):
                    repository.current(f"memory-{index}")
            elif phase == "prepared":
                warm_writer.load_saved(repository)
            gc.collect()
            retained, peak = tracemalloc.get_traced_memory()
            report: dict[str, Any] = {
                "phase": phase,
                "saved_bytes": saved,
                "retained_bytes": retained,
                "peak_bytes": peak,
                "rss_bytes": resident(),
                "entries": len(repository._cache),
                "top_allocations": [str(row) for row in tracemalloc.take_snapshot().statistics("lineno")[:8]],
            }
            roots: dict[str, int] = {}
            seen: set[int] = set()
            for name in ("state", "fragments", "writer", "views"):
                roots[name] = sum(reachable(getattr(entry, name), seen) for entry in repository._cache.values())
            del seen
            report["entry_roots_bytes"] = roots
            reports.append(report)
            tracemalloc.reset_peak()
    finally:
        tracemalloc.stop()
    warnings.warn("WRITER_MEMORY " + json.dumps(reports, sort_keys=True), stacklevel=1)
    assert [report["phase"] for report in reports] == ["saved", "loaded", "prepared"]
    assert all(set(report["entry_roots_bytes"]) == {"state", "fragments", "writer", "views"} for report in reports)
    assert all(size > 0 for size in reports[-1]["entry_roots_bytes"].values())
    assert reports[0]["entries"] == 0
    assert reports[-1]["entries"] == 4
    assert all(entry.writer is not None for entry in repository._cache.values())
    assert all(len(entry.state["tasks"]) == 30 for entry in repository._cache.values())
    assert all(len(entry.state["chat"]) == 100 for entry in repository._cache.values())
