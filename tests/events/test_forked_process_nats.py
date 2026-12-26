"""A process split off from one that uses the store opens its own connection to the message server."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events import nats, state
from scripts.feature_checks import forked_process_bus
from scripts.swarm import fresh_proof
from tests.events.nats_server import running

pytestmark = pytest.mark.wall_clock
CHECKOUT = Path(__file__).resolve().parents[2]
AT_ONCE_S = 10
STARTED = """
import gc, json, os, sys, time
from scripts.events import scheduler_state
from scripts.events.bus import BusClosed
from scripts.events.config import BusConfig
from scripts.events.nats import open_bus
from scripts.hive import hive_state
from scripts.swarm import name_state, store

kept = store.redis_client()
bus = kept.store.records.bus


def ended(child):
    began = time.monotonic()
    code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    return {"code": code, "took": time.monotonic() - began}


def next_number():
    probe = open_bus(BusConfig(backend="nats", url=os.environ["AGENTIHOOKS_BUS_URL"], provision=False))
    number = probe._nc.client_id
    probe.close()
    return number
"""
FIRST_CALL = """
assert OPENED.get("probe") is None
child = os.fork()
if child == 0:
    assert OPENED.get("probe") is None
    sys.exit(0)
print(json.dumps(ended(child)))
"""
PARENT_GOES_ON = """
bus.serve("probe.echo", "worker", lambda subject, data: data)
lease = kept.lock("probe-lease", timeout=60)
assert lease.acquire()
kept.set("probe", "parent")
connection = bus._nc.client_id
child = os.fork()
if child == 0:
    assert kept.get("probe") == store.redis_client().get("probe") == "parent"
    assert kept.store.records.bus._nc.client_id != connection
    assert kept.store.records.bus is store.redis_client().store.records.bus
    gc.collect()
    sys.exit(0)
found = ended(child)
found["same"] = bus._nc.client_id == connection and bus._nc.stats["reconnects"] == 0
found["echo"] = bus.request("probe.echo", b"heard", 2_000).decode()
lease.release()
print(json.dumps(found))
"""
IDLE_CHILD = """
expected = next_number() + 1
child = os.fork()
if child == 0:
    sys.exit(0)
print(json.dumps({**ended(child), "opened": next_number() - expected}))
"""
INHERITED = """
bus._lock.acquire()
child = os.fork()
if child == 0:
    try:
        bus.request("probe.echo", b"", 1_000)
    except BusClosed as refusal:
        assert "another process" in str(refusal)
        bus.close()
        sys.exit(0)
    sys.exit(3)
found = ended(child)
bus._lock.release()
print(json.dumps({**found, "gate": kept.answers()}))
"""


@pytest.fixture
def environ(tmp_path: Path) -> Iterator[dict[str, str]]:
    """The settings of a process on an empty message server, which keeps the names and the hives there too."""
    with running(tmp_path / "nats") as url:
        yield {
            **os.environ,
            "HOME": str(tmp_path),
            "AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks"),
            "AGENTIHOOKS_BUS": "nats",
            "AGENTIHOOKS_BUS_URL": url,
            "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
            "AGENTIHOOKS_STATE_BUS_BUCKETS": "names,hives",
            "AGENTIHOOKS_SCHEDULER_STATE_BACKEND": "bus",
        }


def said(program: str, environ: dict[str, str]) -> dict[str, Any]:
    """What a process that forks once says about its child, which must have ended well and at once."""
    done = subprocess.run(
        [sys.executable, "-c", STARTED + program],
        cwd=CHECKOUT,
        env=environ,
        capture_output=True,
        text=True,
        timeout=100,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    found: dict[str, Any] = json.loads(done.stdout.splitlines()[-1])
    took = found.pop("took")
    assert found.pop("code") == 0, f"the child ended after {took:.1f} s: {done.stderr[-3000:]}"
    assert took < AT_ONCE_S, done.stderr[-3000:]
    return found


@pytest.mark.parametrize(
    "opened",
    [
        "store.redis_client()",
        "kept",
        "name_state.shared_store(None)",
        "hive_state.records(None, 'probe')",
        "scheduler_state.open_scheduler_state('scheduler')",
    ],
)
@pytest.mark.feature("forked-process-own-bus")
def test_the_first_store_call_of_a_forked_child_answers_at_once(environ: dict[str, str], opened: str) -> None:
    assert said(FIRST_CALL.replace("OPENED", opened), environ) == {}


@pytest.mark.feature("forked-process-own-bus")
def test_the_connection_the_subscription_and_the_lease_of_the_parent_go_on(environ: dict[str, str]) -> None:
    assert said(PARENT_GOES_ON, environ) == {"same": True, "echo": "heard"}


@pytest.mark.feature("forked-process-own-bus")
def test_a_child_that_never_uses_the_store_opens_nothing_and_ends_at_once(environ: dict[str, str]) -> None:
    assert said(IDLE_CHILD, environ) == {"opened": 0}


@pytest.mark.feature("forked-process-own-bus")
def test_a_child_is_refused_by_an_inherited_bus_and_closes_nothing_of_it(environ: dict[str, str]) -> None:
    assert said(INHERITED, environ) == {"gate": True}


@pytest.mark.feature("forked-process-own-bus")
def test_the_fresh_check_fails_once_a_child_keeps_the_connection_or_the_loop_holds_its_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = forked_process_bus.own_connection
    assert fresh_proof.CHECKS["forked-process-own-bus"] is check
    assert check()
    with monkeypatch.context() as broken:
        broken.setattr(nats._Loop, "inherited", False)
        assert not check()
    monkeypatch.setattr(state._root, "cache_clear", Mock())
    assert not check()
