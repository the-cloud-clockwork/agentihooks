"""The inbox's own tests, run again with its keys in NATS records instead of Redis."""

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.events.nats_server import running
from tests.inbox.records_backend import URL_ENV

pytestmark = pytest.mark.xdist_group("nats-inbox")

ROOT = Path(__file__).resolve().parents[2]
FILES = (
    "test_store",
    "test_dangling_index",
    "test_pending_set",
    "test_pool",
    "test_closed_life",
    "test_seats",
    "test_seat_registry",
    "test_occupants",
    "test_dispatch",
    "test_settlement",
    "test_confirmation",
    "test_delivery",
    "test_receive",
    "test_outcomes",
    "test_exits",
    "test_wake",
    "test_member_mail",
    "test_reply_relay",
    "test_operator_front_door",
    "test_slave_seat_delivery",
    "test_mailbox_pages",
    "test_index_rebuild_batches",
    "test_seat_memory",
    "test_realtime",
    "test_addresses",
    "test_outbox",
    "test_cli",
)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("records") / "nats") as found:
        yield found


@pytest.mark.parametrize("name", FILES)
def test_the_inbox_tests_hold_on_records(url: str, name: str) -> None:
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "--tb=short"]
    command += [f"tests/inbox/{name}.py"]
    found = subprocess.run(command, cwd=ROOT, env={**os.environ, URL_ENV: url}, capture_output=True, text=True)
    print(found.stdout[-12000:], found.stderr[-2000:])
    assert found.returncode == 0
