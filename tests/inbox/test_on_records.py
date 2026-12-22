"""The inbox's own tests, run again with every key in NATS records instead of Redis."""

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.events.nats_server import running
from tests.inbox.records_backend import STORED_ENV, URL_ENV

ROOT = Path(__file__).resolve().parents[2]
OWN = {"test_on_records.py", "test_record_commands.py"}
FILES = sorted(
    f"tests/inbox/{path.name}"
    for path in Path(__file__).parent.glob("test_*.py")
    if "nats" not in path.name and path.name not in OWN
)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("records") / "nats") as found:
        yield found


@pytest.mark.xdist_group("nats-inbox")
@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("name", FILES)
def test_the_inbox_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    stored = tmp_path / "stored"
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "--tb=short"]
    command += ["-p", "tests.inbox.records_backend", name]
    environ = {**os.environ, URL_ENV: url, STORED_ENV: str(stored)}
    found = subprocess.run(command, cwd=ROOT, env=environ, capture_output=True, text=True)
    print(found.stdout[-12000:], found.stderr[-2000:])
    assert found.returncode == 0
    assert sum(int(line) for line in stored.read_text().split()) > 0
