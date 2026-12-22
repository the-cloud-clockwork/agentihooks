"""A hook opens one connection to NATS at most, and after an outage the next hooks skip NATS."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.inbox import hook_records
from scripts.swarm import hook_redis
from scripts.swarm.hook_redis import client as hook_client
from scripts.swarm.keyspace import ROOT
from tests.events import nats_server
from tests.events.nats_server import running

CHECKOUT = Path(__file__).resolve().parents[2]
NAME = "engineer@a1b2c3-0004"
WORKER = {
    "AGENTIHOOKS_SWARM": "sw",
    "AGENTIHOOKS_AGENT_NAME": NAME,
    "AGENTIHOOKS_SWARM_TASK": "t1",
    "AGENTIHOOKS_SWARM_LANE": "eng",
}
CALL = {"tool_name": "Read", "tool_input": {"file_path": "/etc/hostname"}, "tool_use_id": "u1"}


class Counted:
    """A door in front of a server that counts who comes in."""

    def __init__(self, port: int) -> None:
        self.port, self.came = port, 0
        self.door = socket.create_server(("127.0.0.1", 0))
        self.url = f"nats://127.0.0.1:{self.door.getsockname()[1]}"
        threading.Thread(target=self._let_in, daemon=True).start()

    def _let_in(self) -> None:
        while True:
            try:
                near, _ = self.door.accept()
            except OSError:
                return
            self.came += 1
            far = socket.create_connection(("127.0.0.1", self.port))
            for one, other in ((near, far), (far, near)):
                threading.Thread(target=self._carry, args=(one, other), daemon=True).start()

    @staticmethod
    def _carry(one: socket.socket, other: socket.socket) -> None:
        try:
            while data := one.recv(65536):
                other.sendall(data)
        except OSError:
            pass
        finally:
            other.close()


@pytest.fixture(scope="module")
def door(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Counted]:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import BUCKET, GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    with running(tmp_path_factory.mktemp("door") / "nats") as url:
        bus = open_bus(BusConfig(backend="nats", url=url))
        records = Answering(bus, BUCKET)
        records.provision()
        records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        StoreClient(None, lambda: records).set(f"{ROOT}:swarm:sw:claim:t1", NAME)
        yield Counted(int(url.rpartition(":")[2]))
        bus.close()


def settings(url: str, home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
        "AGENTIHOOKS_SWARM_STORE": "records",
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": url,
        "AGENTIHOOKS_SWARM_REDIS_URL": "redis://127.0.0.1:1/0",
    }


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("event", ["UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"])
def test_a_hook_of_a_worker_opens_one_connection(door: Counted, tmp_path: Path, event: str) -> None:
    payload = {**CALL, "hook_event_name": event, "session_id": "s1", "cwd": str(tmp_path), "tool_response": {}}
    payload["prompt"] = "go on"
    brief_read = tmp_path / ".agentihooks" / "first-read" / "s1"
    brief_read.parent.mkdir(parents=True)
    brief_read.touch()
    kept = {name: os.environ[name] for name in ("PATH", "LANG", "LD_LIBRARY_PATH") if name in os.environ}
    before = door.came
    done = subprocess.run(
        [sys.executable, "-m", "hooks"],
        cwd=CHECKOUT,
        env={**kept, **settings(door.url, tmp_path), **WORKER},
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert door.came - before == 1


@pytest.mark.feature("hooks-follow-the-records")
def test_every_way_to_the_store_shares_the_one_connection_of_a_hook(
    door: Counted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import hook_process, store

    for name, value in settings(door.url, tmp_path).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(hook_redis, "client", hook_client)
    monkeypatch.setattr(hook_redis, "_clients", {})
    monkeypatch.setattr(hook_process, "active", True)
    hook_records._opened.cache_clear()
    store._pooled_client.cache_clear()
    before = door.came
    key = f"{ROOT}:swarm:sw:claim:t1"
    clients: list[Any] = [hook_redis.client(), store.connect().redis, store.connect().redis]
    assert [client.get(key) for client in clients] == [NAME] * 3
    assert door.came - before == 1
    hook_records._opened.cache_clear()
    store._pooled_client.cache_clear()


@pytest.fixture
def tls_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A server that never greets a client which waits for the greeting before it starts TLS."""
    cert, key, config = (tmp_path / name for name in ("cert.pem", "key.pem", "tls.conf"))
    name = ("-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost")
    made = ("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", *name)
    subprocess.run([*made, "-keyout", key, "-out", cert], check=True, capture_output=True)
    config.write_text(
        f'host: 127.0.0.1\nport: -1\nports_file_dir: "{tmp_path}"\njetstream: {{store_dir: "{tmp_path / "js"}"}}\n'
        f'tls {{cert_file: "{cert}", key_file: "{key}", handshake_first: true}}\n'
    )
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    server = nats_server.binary()
    with (tmp_path / "tls.log").open("w") as log:
        process = subprocess.Popen([server, "-c", str(config)], stdout=log, stderr=log)
    try:
        found = nats_server._wait_url(tmp_path / f"{Path(server).name}_{process.pid}.ports", process)
        yield f"tls://localhost:{found.rpartition(':')[2]}"
    finally:
        process.terminate()
        process.wait(10)


@pytest.mark.feature("hooks-follow-the-records")
def test_a_hook_starts_tls_without_waiting_for_the_servers_greeting(
    tls_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import BUCKET, GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    with pytest.raises(TimeoutError):
        open_bus(BusConfig(backend="nats", url=tls_url, provision=False, scoped=True, connect_s=0.5))
    bus = open_bus(BusConfig(backend="nats", url=tls_url, tls_first=True))
    records = Answering(bus, BUCKET)
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    StoreClient(None, lambda: records).set("probe", "seen")
    for name, value in settings(tls_url, tmp_path).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(hook_redis, "client", hook_client)
    monkeypatch.setattr(hook_redis, "_clients", {})
    hook_records._opened.cache_clear()
    assert hook_redis.client().get("probe") == "seen"
    hook_records._opened.cache_clear()
    bus.close()


@pytest.mark.feature("hooks-follow-the-records")
def test_the_next_hooks_skip_a_nats_that_did_not_answer_for_a_while(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from redis.exceptions import RedisError

    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"nats://127.0.0.1:{silent.getsockname()[1]}"
        for name, value in settings(url, tmp_path).items():
            monkeypatch.setenv(name, value)
        hook_records._opened.cache_clear()
        with pytest.raises(RedisError, match="nats is unreachable|nats did not answer"):
            hook_records.follow(None).ping()
        begun = time.monotonic()
        with pytest.raises(RedisError, match="did not answer a hook less than 15 s ago"):
            hook_records.follow(None).ping()
        assert time.monotonic() - begun < 0.1
        mark = hook_records._mark(url)
        os.utime(mark, (time.time() - 16, time.time() - 16))
        assert not hook_records._silent(url)
        assert not hook_records._silent("nats://another:4222")


@pytest.mark.feature("hooks-follow-the-records")
def test_only_a_gate_that_gets_no_answer_counts_as_a_silent_nats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from redis.exceptions import RedisError

    from scripts.inbox.record_client import GATE

    class Stuck:
        class _config:
            credentials = None

        class _loop:
            @staticmethod
            def run(call: Any) -> Any:
                return asyncio.run(call)

    async def never(records: Any, keys: list[str]) -> None:
        await asyncio.sleep(60)

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(hook_records, "ANSWER_S", 0.01)
    monkeypatch.setattr(hook_records.Brief, "_last_all", never)
    brief = hook_records.Brief(Stuck(), "nats://stuck:4222")
    for key, silent in (("a large item", False), (GATE, True)):
        with pytest.raises(RedisError):
            brief.get(key)
        assert hook_records._silent("nats://stuck:4222") is silent
