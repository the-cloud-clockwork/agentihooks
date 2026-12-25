"""A NATS server nobody prepared holds the swarm's keys after the first process of a new stack opened the store."""

import os
import subprocess
import sys
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox.record_client import BUCKET, GATE, LOGIN_BUCKET, ON_RECORDS, ON_REDIS, StoreClient, open_records
from scripts.inbox.record_store import Answering
from tests.events.nats_server import running

pytestmark = [
    pytest.mark.wall_clock,
    pytest.mark.xdist_group("nats-inbox"),
]
CHECKOUT = Path(__file__).resolve().parents[2]
ADDRESSES = ("REDIS_URL", "AGENTIHOOKS_SWARM_REDIS_URL", "AGENTIHOOKS_HIVE_REDIS_URL")
PASS = """
import sys
from scripts.swarm import controller
raise SystemExit(controller.main(sys.argv[1:]))
"""


@pytest.fixture
def fresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The address of an empty NATS server, in a process set up the way the chart and Compose set one up."""
    state: Any = import_module("scripts.events.state")
    for name in ADDRESSES:
        monkeypatch.delenv(name, raising=False)
    with running(tmp_path / "nats") as url:
        for name, value in {
            "AGENTIHOOKS_BUS": "nats",
            "AGENTIHOOKS_BUS_URL": url,
            "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
            "AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks"),
        }.items():
            monkeypatch.setenv(name, value)
        state._root.cache_clear()
        yield url
        state._root.cache_clear()


def plain(url: str) -> Answering:
    """The same buckets as another process sees them, which creates nothing."""
    return Answering(open_bus(BusConfig(backend="nats", url=url, provision=False)), BUCKET, LOGIN_BUCKET)


@pytest.mark.feature("stack-starts-on-records")
def test_the_first_process_makes_the_buckets_and_opens_the_gate(fresh: str) -> None:
    client = StoreClient(None, open_records)
    client.set("agentihooks:swarm:first", "kept")
    seen = plain(fresh)
    assert seen.get(GATE).value == ON_RECORDS.encode()
    assert StoreClient(None, lambda: seen).get("agentihooks:swarm:first") == "kept"


@pytest.mark.feature("stack-starts-on-records")
def test_a_gate_that_says_redis_is_left_alone(fresh: str) -> None:
    other = Answering(open_bus(BusConfig(backend="nats", url=fresh)), BUCKET, LOGIN_BUCKET)
    other.provision()
    other.run(lambda step: step.put(GATE, ON_REDIS.encode()))
    assert open_records().get(GATE).value == ON_REDIS.encode()


@pytest.mark.feature("stack-starts-on-records")
def test_two_processes_that_start_at_once_end_with_one_open_store(fresh: str) -> None:
    opened = (
        "from scripts.inbox.record_client import GATE, open_records; print(open_records().get(GATE).value.decode())"
    )
    both = [
        subprocess.Popen([sys.executable, "-c", opened], cwd=CHECKOUT, env={**os.environ}, stdout=subprocess.PIPE)
        for _ in range(2)
    ]
    assert [each.communicate(timeout=60)[0].decode().strip() for each in both] == [ON_RECORDS, ON_RECORDS]


@pytest.mark.feature("stack-starts-on-records")
def test_a_controller_pass_runs_on_a_fresh_server_with_no_store_and_no_redis_named(fresh: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", PASS, "run", "--once"],
        cwd=CHECKOUT,
        env={**os.environ, "HOME": os.environ["AGENTIHOOKS_HOME"]},
        capture_output=True,
        text=True,
        timeout=100,
    )
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
    assert '"outcome": "ok"' in done.stdout
