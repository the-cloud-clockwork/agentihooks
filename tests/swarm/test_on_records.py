"""The fencing tests of the core store, run again with every key in NATS records instead of Redis."""

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.events.nats_server import running
from tests.inbox.records_backend import STORED_ENV, URL_ENV

ROOT = Path(__file__).resolve().parents[2]
FILES = (
    "test_execution_concurrency.py",
    "test_execution_unchanged_put.py",
    "test_fence_watch.py",
    "test_fencing_records.py",
    "test_lease_cache_records.py",
    "test_managed_index.py",
    "test_master_operator_grace.py",
    "test_recovery_archive_reads.py",
)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("records") / "nats") as found:
        yield found


@pytest.mark.feature("fenced-batch-on-records")
@pytest.mark.parametrize("name", FILES)
def test_the_fencing_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    stored = tmp_path / "stored"
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "--tb=short"]
    command += ["-p", "tests.inbox.records_backend", f"tests/swarm/{name}"]
    environ = {**os.environ, URL_ENV: url, STORED_ENV: str(stored)}
    found = subprocess.run(command, cwd=ROOT, env=environ, capture_output=True, text=True)
    print(found.stdout[-12000:], found.stderr[-2000:])
    assert found.returncode == 0
    assert sum(int(line) for line in stored.read_text().split()) > 0
