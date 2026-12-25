"""A stack that starts empty, with no Redis, creates its record buckets and says its keys live there."""

import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox.record_client import GATE, ON_RECORDS, ON_REDIS
from scripts.inbox.record_store import Answering
from scripts.events.record_names import BUCKET, LOGIN_BUCKET
from tests.events.nats_server import running

pytestmark = [
    pytest.mark.wall_clock,
    pytest.mark.xdist_group("nats-inbox"),
    pytest.mark.feature("stack-starts-on-records"),
]

ROOT = Path(__file__).resolve().parents[2]
WRITE_AND_READ = """
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import redis_client
client = redis_client()
client.set(f"{ROOT}:fresh", "kept")
print(client.get(f"{ROOT}:fresh"))
"""
ONE_PASS = """
import sys
from scripts.swarm import controller
raise SystemExit(controller.main(["run", "--once"]))
"""


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with running(tmp_path / "nats") as found:
        yield found


def ran(home: Path, url: str, code: str, **more: str) -> subprocess.CompletedProcess[str]:
    kept = {name: value for name, value in os.environ.items() if name in ("PATH", "LANG", "LD_LIBRARY_PATH")}
    environ = {
        **kept,
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": url,
        **more,
    }
    return subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=environ, capture_output=True, text=True, timeout=100
    )


def gate(url: str) -> bytes | None:
    bus = open_bus(BusConfig(backend="nats", url=url))
    try:
        return Answering(bus, BUCKET, LOGIN_BUCKET).get(GATE).value
    finally:
        bus.close()


def test_a_fresh_stack_keeps_its_keys_in_records_and_runs_a_controller_pass(url: str, tmp_path: Path) -> None:
    told = ran(tmp_path, url, WRITE_AND_READ, AGENTIHOOKS_SWARM_STORE_CREATE="1")
    assert told.stdout.strip() == "kept", told.stderr[-3000:]
    assert gate(url) == ON_RECORDS.encode()
    passed = ran(tmp_path, url, ONE_PASS, AGENTIHOOKS_SWARM_STORE_CREATE="1")
    assert '"outcome": "ok"' in passed.stdout, (passed.stdout + passed.stderr)[-3000:]


def test_processes_that_start_together_end_with_one_store(url: str, tmp_path: Path) -> None:
    with ThreadPoolExecutor(4) as pool:
        told = [
            *pool.map(lambda _: ran(tmp_path, url, WRITE_AND_READ, AGENTIHOOKS_SWARM_STORE_CREATE="1"), range(4))
        ]
    assert [one.stdout.strip() for one in told] == ["kept"] * 4, [one.stderr[-1000:] for one in told]
    assert gate(url) == ON_RECORDS.encode()


@pytest.mark.parametrize(
    "more",
    [
        {},
        {
            "AGENTIHOOKS_SWARM_STORE": "records",
            "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
            "AGENTIHOOKS_SWARM_REDIS_URL": "redis://127.0.0.1:1/0",
        },
    ],
    ids=["without the setting", "with a Redis address"],
)
def test_no_other_process_says_where_the_keys_live(url: str, tmp_path: Path, more: dict[str, str]) -> None:
    bus = open_bus(BusConfig(backend="nats", url=url))
    Answering(bus, BUCKET, LOGIN_BUCKET).provision()
    bus.close()
    ran(tmp_path, url, WRITE_AND_READ, **more)
    assert gate(url) is None


def test_a_gate_that_names_redis_is_left_as_it_is(url: str, tmp_path: Path) -> None:
    bus = open_bus(BusConfig(backend="nats", url=url))
    records = Answering(bus, BUCKET, LOGIN_BUCKET)
    records.provision()
    records.run(lambda step: step.put(GATE, ON_REDIS.encode()))
    bus.close()
    assert ran(tmp_path, url, WRITE_AND_READ, AGENTIHOOKS_SWARM_STORE_CREATE="1").returncode != 0
    assert gate(url) == ON_REDIS.encode()
