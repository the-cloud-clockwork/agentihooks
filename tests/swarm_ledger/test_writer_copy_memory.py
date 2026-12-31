import gc
import json
import threading
import tracemalloc
import warnings
import weakref
from collections.abc import Iterable
from pathlib import Path

import pytest

from scripts.swarm_ledger.repository import host_entries
from scripts.swarm_ledger.repository.entry import Entry
from scripts.swarm_ledger.repository.fragments import document


@pytest.mark.feature("ledger-writer-start-memory")
def test_slow_saved_copies_hold_only_the_running_and_latest_writer_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies = host_entries.Copies(tmp_path, "writer-copy-replay")
    begun, release = threading.Event(), threading.Event()
    original = host_entries.write

    def delayed(file: Path, generation: int, text: Iterable[str]) -> None:
        if not begun.is_set():
            begun.set()
            assert release.wait(10.0)
        original(file, generation, text)

    monkeypatch.setattr(host_entries, "write", delayed)
    refs: list[weakref.ReferenceType[Entry]] = []
    tracemalloc.start()
    try:
        with host_entries.saved_behind(copies):
            try:
                for generation in range(1, 18):
                    state = {"_meta": {"rev": generation}, "chat": [{"text": f"{generation}:" + "x" * (512 * 1024)}]}
                    fragments = document(state)
                    entry = Entry(generation, None, fragments.value, fragments)
                    refs.append(weakref.ref(entry))
                    copies.run(copies.keep, "writer", entry, True)
                    if generation == 1:
                        assert begun.wait(10.0)
                    del entry, state, fragments
                gc.collect()
                retained, peak = tracemalloc.get_traced_memory()
                live = sum(ref() is not None for ref in refs)
            finally:
                release.set()
    finally:
        tracemalloc.stop()
    saved = copies.adopt("writer", 17)
    assert saved is not None and saved.generation == 17
    assert saved.state["chat"][0]["text"] == "17:" + "x" * (512 * 1024)
    report = {"queued_updates": 17, "entry_objects_retained": live, "retained_bytes": retained, "peak_bytes": peak}
    warnings.warn("WRITER_COPY_MEMORY " + json.dumps(report, sort_keys=True), stacklevel=1)
    assert live <= 2, report
    assert retained < 3 * 1024 * 1024, report


@pytest.mark.feature("ledger-writer-start-memory")
def test_saved_copy_coalescing_preserves_purge_order_and_other_ledgers(tmp_path: Path) -> None:
    copies = host_entries.Copies(tmp_path, "ordered-copy-replay")
    begun, release = threading.Event(), threading.Event()

    def blocked() -> None:
        begun.set()
        assert release.wait(10.0)

    def entry(generation: int) -> Entry:
        fragments = document({"_meta": {"rev": generation}, "chat": []})
        return Entry(generation, None, fragments.value, fragments)

    with host_entries.saved_behind(copies):
        try:
            copies.run(blocked)
            assert begun.wait(10.0)
            copies.run(copies.keep, "writer", entry(1), True)
            copies.purge("writer")
            copies.run(copies.keep, "writer", entry(3), True)
            copies.run(copies.keep, "other", entry(20), True)
            copies.run(copies.keep, "other", entry(19), False)
        finally:
            release.set()
    writer = copies.adopt("writer", 3)
    other = copies.adopt("other", 20)
    assert writer is not None and writer.generation == 3
    assert other is not None and other.generation == 20
