"""The inbox's own tests, run again through the inbox's client: with its keys in NATS records, and passed to Redis."""

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.events.nats_server import running
from tests.inbox.records_backend import MIXED_ENV, STORED_ENV, URL_ENV

ROOT = Path(__file__).resolve().parents[2]
OTHERS = (
    "tests/hub/test_inbox_wake.py",
    "tests/swarm/test_snapshot.py",
    "tests/doctor/test_inbox_rate.py",
    "tests/swarm/test_gone_inbox_reads.py",
    "tests/tick/steps/test_page_relay.py",
    "tests/test_swarm_v2_master_scale.py",
    "tests/test_swarm_v2_two_hives.py",
)
FILES = sorted(
    f"tests/inbox/{path.name}"
    for path in Path(__file__).parent.glob("test_*.py")
    if "nats" not in path.name and path.name != Path(__file__).name
) + [*OTHERS]
MIXED: frozenset[str] = frozenset()


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("records") / "nats") as found:
        yield found


def _run(name: str, folder: Path, environ: dict[str, str]) -> None:
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "--tb=short"]
    command += ["-p", "tests.inbox.records_backend", name]
    found = subprocess.run(command, cwd=ROOT, env={**os.environ, **environ}, capture_output=True, text=True)
    print(found.stdout[-12000:], found.stderr[-2000:])
    assert found.returncode == 0


@pytest.mark.xdist_group("nats-inbox")
@pytest.mark.parametrize("name", FILES)
def test_the_inbox_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    stored, mixed = tmp_path / "stored", tmp_path / "mixed"
    mixed.touch()
    _run(name, tmp_path, {URL_ENV: url, STORED_ENV: str(stored), MIXED_ENV: str(mixed)})
    assert sum(int(line) for line in stored.read_text().split()) > 0
    assert set(mixed.read_text().splitlines()) <= MIXED


@pytest.mark.parametrize("name", FILES)
def test_the_inbox_tests_hold_through_the_client_on_redis(name: str, tmp_path: Path) -> None:
    _run(name, tmp_path, {})
