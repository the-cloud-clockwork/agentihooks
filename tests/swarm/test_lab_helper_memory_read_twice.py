from pathlib import Path

import pytest

from scripts.ci_lab import sandbox
from scripts.feature_checks.registered import lab_helper_memory_read_twice


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
def test_the_registered_memory_check_replays_the_landed_accounting() -> None:
    assert lab_helper_memory_read_twice.check()


@pytest.mark.feature("lab-unit-memory-of-whole-tree")
@pytest.mark.parametrize("reading", ["stale", "smaller"])
def test_the_registered_memory_check_rejects_stale_or_smaller_records(
    monkeypatch: pytest.MonkeyPatch, reading: str
) -> None:
    def broken(root: int, proc: Path = Path("/proc")) -> int:
        pids = [int(folder.name) for folder in proc.iterdir()]
        records = {}
        for _ in range(2 if reading == "smaller" else 1):
            records = {pid: sandbox._held(proc / str(pid))[0] for pid in pids}
        return records[root] if reading == "smaller" else sum(records.values())

    monkeypatch.setattr(sandbox, "tree_bytes", broken)
    assert not lab_helper_memory_read_twice.check()
