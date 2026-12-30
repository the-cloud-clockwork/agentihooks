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

from scripts.events import tls_first
from scripts.inbox import hook_records
from scripts.swarm import hook_redis
from scripts.swarm.hook_redis import client as hook_client
from scripts.swarm.keyspace import ROOT
from tests.events import nats_server
from tests.events.nats_server import running

pytestmark = pytest.mark.wall_clock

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
    """A door in front of a server that counts who comes in. bus and records go past it."""

    bus: Any
    records: Any

    def __init__(self, port: int, first_late_s: float = 0.0) -> None:
        self.port, self.came, self.first_late_s = port, 0, first_late_s
        self.door = socket.create_server(("127.0.0.1", 0))
        self.url = f"nats://127.0.0.1:{self.door.getsockname()[1]}"
        self.thread = threading.Thread(target=self._let_in, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.door.shutdown(socket.SHUT_RDWR)
        self.door.close()
        self.thread.join()

    def _let_in(self) -> None:
        while True:
            try:
                near, _ = self.door.accept()
            except OSError:
                return
            self.came += 1
            far = socket.create_connection(("127.0.0.1", self.port))
            late_s = self.first_late_s if self.came == 1 else 0.0
            for one, other, wait_s in ((near, far, late_s), (far, near, 0.0)):
                threading.Thread(target=self._carry, args=(one, other, wait_s), daemon=True).start()

    @staticmethod
    def _carry(one: socket.socket, other: socket.socket, wait_s: float) -> None:
        time.sleep(wait_s)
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
        StoreClient(lambda: records).set(f"{ROOT}:swarm:sw:claim:t1", NAME)
        counted = Counted(int(url.rpartition(":")[2]))
        counted.bus, counted.records = bus, records
        try:
            yield counted
        finally:
            counted.close()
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


def run_hook(url: str, home: Path, event: str, **environ: str) -> float:
    """Run a real hook process of a worker whose brief is read. The answer is how long it took."""
    payload = {**CALL, "hook_event_name": event, "session_id": "s1", "cwd": str(home), "tool_response": {}}
    payload["prompt"] = "go on"
    brief_read = home / ".agentihooks" / "first-read" / "s1"
    brief_read.parent.mkdir(parents=True, exist_ok=True)
    brief_read.touch()
    kept = {name: os.environ[name] for name in ("PATH", "LANG", "LD_LIBRARY_PATH") if name in os.environ}
    begun = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-m", "hooks"],
        cwd=CHECKOUT,
        env={**kept, **settings(url, home), **WORKER, **environ},
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return time.monotonic() - begun


def next_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """Go on as the next hook process of the same host: what the last one kept in memory is gone, its files are not."""
    monkeypatch.setattr(hook_records, "_unanswered", set())
    monkeypatch.setattr(hook_redis, "_clients", {})
    hook_records._opened.cache_clear()


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("event", ["UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"])
def test_a_hook_of_a_worker_opens_one_connection(door: Counted, tmp_path: Path, event: str) -> None:
    before = door.came
    run_hook(door.url, tmp_path, event)
    assert door.came - before == 1


@pytest.mark.feature("hooks-follow-the-records")
def test_the_claim_fence_of_a_worker_opens_a_second_connection(door: Counted, tmp_path: Path) -> None:
    fence = {"key": "work", "revision": 7}
    door.bus.state("spoke-work").create("work", json.dumps({"state": "started", "claim_revision": 7}).encode())
    before = door.came
    run_hook(door.url, tmp_path, "PreToolUse", AGENTIHOOKS_CLAIM_FENCE=json.dumps(fence))
    assert door.came - before == 2


@pytest.mark.feature("hooks-follow-the-records")
def test_a_real_hook_goes_on_at_a_gate_that_does_not_say_records(door: Counted, tmp_path: Path) -> None:
    from scripts.inbox.record_client import GATE, ON_RECORDS

    door.records.run(lambda step: step.put(GATE, b"redis"))
    try:
        assert run_hook(door.url, tmp_path, "PreToolUse") < 15
    finally:
        door.records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    assert not hook_records._recently(door.url)


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("package", ["nats", "cryptography"])
def test_a_real_hook_goes_on_without_a_package_nats_needs(
    door: Counted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, package: str
) -> None:
    import builtins

    from scripts.storage.errors import StoreGone
    from scripts.swarm import hook_process

    (tmp_path / "hidden").mkdir()
    (tmp_path / "hidden" / f"{package}.py").write_text(f"raise ImportError('no {package}')\n")
    before = door.came
    run_hook(door.url, tmp_path, "PreToolUse", PYTHONPATH=str(tmp_path / "hidden"))
    assert door.came == before

    found = builtins.__import__

    def hiding(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "scripts.inbox" and "hook_records" in (args[2] or ()):
            raise ImportError(f"no {package}")
        return found(name, *args, **kwargs)

    for name, value in settings(door.url, tmp_path).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(hook_redis, "_clients", {})
    monkeypatch.setattr(hook_process, "active", True)
    monkeypatch.setattr(builtins, "__import__", hiding)
    for ask in (hook_client, hook_process.follow):
        with pytest.raises(StoreGone, match=f"lacks a package for it: no {package}"):
            ask()


@pytest.mark.feature("hooks-follow-the-records")
def test_a_real_hook_goes_on_beside_a_silent_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / ".agentihooks"))
    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"nats://127.0.0.1:{silent.getsockname()[1]}"
        for held in (False, True):
            assert run_hook(url, tmp_path, "PreToolUse") < 15
            assert hook_records._recently(url) is held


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
    client = hook_redis.client()
    try:
        clients: list[Any] = [client, store.connect().redis, store.connect().redis]
        assert [one.get(key) for one in clients] == [NAME] * 3
        assert door.came - before == 1
    finally:
        client.store.records.bus.close()
        hook_records._opened.cache_clear()
        store._pooled_client.cache_clear()


@pytest.fixture
def tls_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[str]:
    """A server with TLS that greets only once the handshake is done, one that waits 0.3 s for it as the message servers
    do, or a stock one that greets first."""
    cert, key, config = (tmp_path / name for name in ("cert.pem", "key.pem", "tls.conf"))
    name = ("-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost")
    made = ("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", *name)
    subprocess.run([*made, "-keyout", key, "-out", cert], check=True, capture_output=True)
    held = {"handshake first": ", handshake_first: true", "greets late": ', handshake_first: "300ms"'}
    first = held.get(request.param, "")
    if not first:
        monkeypatch.setattr(tls_first, "HELD_S", 30.0)
    with nats_server.storage(tmp_path / "js") as store:
        config.write_text(
            f'host: 127.0.0.1\nport: -1\nports_file_dir: "{tmp_path}"\n'
            f'jetstream: {{store_dir: "{store}", max_file_store: {nats_server.STORE_LIMIT}}}\n'
            f'tls {{cert_file: "{cert}", key_file: "{key}"{first}}}\n'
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


@pytest.fixture(params=("memory", "disk"))
def storage_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Path:
    memory = tmp_path / "memory"
    memory.mkdir()
    monkeypatch.setattr(nats_server, "MEMORY", memory)
    monkeypatch.setattr(nats_server, "MEMORY_ROOM", 0 if request.param == "memory" else 1 << 60)
    return memory if request.param == "memory" else tmp_path


@pytest.mark.feature("ci-nats-test-stores")
@pytest.mark.usefixtures("storage_root")
@pytest.mark.parametrize("tls_url", ["handshake first"], indirect=True)
def test_tls_server_uses_available_memory_and_keeps_the_disk_fallback(
    storage_root: Path, tls_url: str, tmp_path: Path
) -> None:
    assert tls_url.startswith("tls://localhost:")
    config = (tmp_path / "tls.conf").read_text()
    store = config.split('store_dir: "', 1)[1].split('"', 1)[0]
    assert Path(store).is_relative_to(storage_root)
    if storage_root == tmp_path:
        assert Path(store) == tmp_path / "js"
    assert f"max_file_store: {nats_server.STORE_LIMIT}" in config


@pytest.mark.feature("command-ends-with-its-error")
@pytest.mark.parametrize("tls_url", ["handshake first"], indirect=True)
def test_a_failed_command_on_a_tls_store_ends_with_its_own_error(tls_url: str, tmp_path: Path) -> None:
    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.inbox.record_client import BUCKET, GATE, ON_RECORDS
    from scripts.inbox.record_store import Answering

    bus = nats.open_bus(BusConfig(backend="nats", url=tls_url, tls_first=True))
    records = Answering(bus, BUCKET)
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    bus.close()
    kept = {
        name: os.environ[name] for name in ("PATH", "LANG", "LD_LIBRARY_PATH", "SSL_CERT_FILE") if name in os.environ
    }
    done = subprocess.run(
        [sys.executable, "-m", "scripts.entry", "msg", "read", "no-such-item"],
        cwd=CHECKOUT,
        env={**kept, **settings(tls_url, tmp_path), **WORKER},
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert done.returncode == 1, done.stderr[-2000:]
    assert done.stderr.splitlines()[-1] == "agentihooks msg: no message no-such-item"


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("tls_url", ["handshake first", "greets first"], indirect=True)
def test_a_hook_starts_tls_at_once_and_goes_the_usual_way_where_the_server_greets_first(
    tls_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.inbox.record_client import BUCKET, GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    stock = "greets first" in request.node.callspec.id
    if not stock:
        with pytest.raises(TimeoutError):
            nats.open_bus(BusConfig(backend="nats", url=tls_url, provision=False, scoped=True, connect_s=0.5))
    bus = nats.open_bus(BusConfig(backend="nats", url=tls_url, tls_first=not stock))
    records = Answering(bus, BUCKET)
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    StoreClient(lambda: records).set("probe", "seen")
    for name, value in settings(tls_url, tmp_path).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(hook_redis, "client", hook_client)
    monkeypatch.setattr(hook_records, "CONNECT_S", 5.0)
    opened, tried = nats.open_bus, list[bool]()
    monkeypatch.setattr(nats, "open_bus", lambda config: tried.append(config.tls_first) or opened(config))
    for _ in range(2):
        monkeypatch.setattr(hook_redis, "_clients", {})
        hook_records._opened.cache_clear()
        client = hook_redis.client()
        try:
            assert client.get("probe") == "seen"
        finally:
            client.store.records.bus.close()
    assert tried == ([True, False, False] if stock else [True, True])
    assert not hook_records._recently(tls_url)
    hook_records._opened.cache_clear()
    bus.close()


@pytest.mark.feature("state-store-starts-tls-at-once")
@pytest.mark.parametrize("tls_url", ["handshake first", "greets first"], indirect=True)
def test_the_state_store_starts_tls_at_once_and_goes_the_usual_way_where_the_server_greets_first(
    tls_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    from scripts.events import nats, state
    from scripts.events.config import BusConfig

    stock = "greets first" in request.node.callspec.id
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    provisioned = nats.open_bus(BusConfig(backend="nats", url=tls_url, tls_first=not stock))
    opened, tried = nats.open_bus, list[bool]()
    monkeypatch.setattr(nats, "open_bus", lambda config: tried.append(config.tls_first) or opened(config))
    for _ in range(2):
        state._root.cache_clear()
        state._root(BusConfig(backend="nats", url=tls_url, provision=False)).close()
    state._root.cache_clear()
    provisioned.close()
    assert tried == ([True, False, False] if stock else [True, True])


@pytest.mark.feature("claim-check-answers-in-time")
@pytest.mark.parametrize("tls_url", ["handshake first", "greets first"], indirect=True)
def test_the_claim_check_starts_tls_at_once_and_goes_the_usual_way_where_the_server_greets_first(
    tls_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    from hooks.context import claim_fence
    from scripts.events import nats
    from scripts.events.config import BusConfig

    stock = "greets first" in request.node.callspec.id
    hub = nats.open_bus(BusConfig(backend="nats", url=tls_url, tls_first=not stock))
    hub.state("spoke-work").create("work", json.dumps({"state": "started", "claim_revision": 7}).encode())
    fenced = {**settings(tls_url, tmp_path), "AGENTIHOOKS_BUS_BIND": "1", "AGENTIHOOKS_SWARM": "sw"}
    for name, value in fenced.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(claim_fence, "READ_S", 5.0)
    opened, tried = claim_fence.open_bus, list[bool]()

    def noted(config: BusConfig) -> Any:
        tried.append(config.tls_first)
        return opened(config)

    monkeypatch.setattr(claim_fence, "open_bus", noted)
    answers = [claim_fence.owned(json.dumps({"key": "work", "revision": revision})) for revision in (7, 6)]
    hub.close()
    assert answers == [True, False]
    assert tried == ([True, False, False] if stock else [True, True])


@pytest.mark.feature("late-client-keeps-fast-opening")
@pytest.mark.parametrize("tls_url", ["greets late"], indirect=True)
def test_one_late_client_leaves_the_fast_opening_on_for_its_host(
    tls_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    from scripts.events import nats
    from scripts.events.config import BusConfig

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    late = Counted(int(tls_url.rpartition(":")[2]), first_late_s=0.6)
    request.addfinalizer(late.close)
    config = BusConfig(backend="nats", url=late.url.replace("nats://127.0.0.1", "tls://localhost"), provision=False)
    tried: list[bool] = []

    def noted(config: BusConfig) -> Any:
        tried.append(config.tls_first)
        return nats.open_bus(config)

    for _ in range(2):
        tls_first.opened(config, noted).close()
    assert tried[:3] == [True, False, True]


@pytest.mark.feature("one-silent-hook-holds-no-host")
@pytest.mark.xdist_group("hook-handshake-isolation")
@pytest.mark.parametrize("tls_url", ["greets late"], indirect=True)
def test_a_hook_with_a_late_handshake_fails_alone_and_the_next_hook_is_answered(
    tls_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.inbox.record_client import BUCKET, GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering
    from scripts.storage.errors import StoreError

    bus = nats.open_bus(BusConfig(backend="nats", url=tls_url, tls_first=True))
    records = Answering(bus, BUCKET)
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    StoreClient(lambda: records).set("probe", "seen")
    late = Counted(int(tls_url.rpartition(":")[2]), first_late_s=0.6)
    request.addfinalizer(late.close)
    url = late.url.replace("nats://127.0.0.1", "tls://localhost")
    for name, value in settings(url, tmp_path).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(hook_redis, "client", hook_client)
    opened, tried = nats.open_bus, list[bool]()
    monkeypatch.setattr(nats, "open_bus", lambda config: tried.append(config.tls_first) or opened(config))
    next_hook(monkeypatch)
    with pytest.raises(StoreError, match="nats is unreachable"):
        hook_redis.client()
    assert tried == [True, False]
    next_hook(monkeypatch)
    monkeypatch.setattr(hook_records, "CONNECT_S", 5.0)
    client = hook_redis.client()
    try:
        assert client.get("probe") == "seen"
        assert tried == [True, False, True]
    finally:
        client.store.records.bus.close()
        hook_records._opened.cache_clear()
        bus.close()
    assert client.store.records.bus._loop.closed


@pytest.mark.feature("hooks-follow-the-records")
def test_the_next_hooks_skip_a_nats_that_did_not_answer_for_a_while(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import StoreError

    skipped = "did not answer a hook less than 15 s ago"
    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"nats://127.0.0.1:{silent.getsockname()[1]}"
        for name, value in settings(url, tmp_path).items():
            monkeypatch.setenv(name, value)
        for held in (False, True):
            next_hook(monkeypatch)
            with pytest.raises(StoreError, match="nats is unreachable|nats did not answer: "):
                hook_records.follow().ping()
            begun = time.monotonic()
            with pytest.raises(StoreError, match=skipped):
                hook_records.follow().ping()
            assert time.monotonic() - begun < 0.1
            assert hook_records._recently(url) is held
        next_hook(monkeypatch)
        with pytest.raises(StoreError, match=skipped):
            hook_records.follow().ping()
        mark = tls_first.mark(url)
        os.utime(mark, (time.time() - 16, time.time() - 16))
        assert not hook_records._recently(url)
        assert not hook_records._recently("nats://another:4222")


@pytest.mark.feature("hooks-follow-the-records")
def test_only_a_gate_that_gets_no_answer_counts_as_a_silent_nats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from scripts.events.nats import Refusals
    from scripts.inbox.record_client import GATE
    from scripts.storage.errors import StoreError

    class Stuck:
        _refusals = Refusals()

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
    monkeypatch.setattr(hook_records.Answering, "_last_all", never)
    brief = hook_records.Brief(Stuck(), "nats://stuck:4222", "a login")
    for key, silent in (("a large item", False), ("a large item", False), (GATE, False), (GATE, True)):
        next_hook(monkeypatch)
        with pytest.raises(StoreError):
            brief.get(key)
        assert hook_records._recently("nats://stuck:4222") is silent
    assert not hook_records._recently("a login")


REFUSING = 'authorization: {users: [{user: a, password: b, permissions: {publish: {deny: ["$JS.>"]}}}]}\n'


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("case", ["missing", "malformed", "unreadable", "slow", "no right"])
def test_a_login_that_fails_stops_only_the_hooks_that_have_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from scripts.events import config as bus_config
    from scripts.storage.errors import StoreError

    config = tmp_path / "users.conf"
    config.write_text(f'host: 127.0.0.1\nport: -1\nports_file_dir: "{tmp_path}"\n{REFUSING}')
    server = nats_server.binary()
    with (tmp_path / "users.log").open("w") as log:
        process = subprocess.Popen([server, "-c", str(config)], stdout=log, stderr=log)
    try:
        port = nats_server._wait_url(tmp_path / f"{Path(server).name}_{process.pid}.ports", process).rpartition(":")[2]
        url = f"nats://a:b@127.0.0.1:{port}" if case == "no right" else f"nats://127.0.0.1:{port}"
        (tmp_path / "bad").write_text("no login")
        reference = {"malformed": str(tmp_path / "bad"), "unreadable": str(tmp_path / "none")}.get(case, "")
        for name, value in {**settings(url, tmp_path), "AGENTIHOOKS_BUS_CREDENTIALS": reference}.items():
            monkeypatch.setenv(name, value)
        if case == "slow":
            monkeypatch.setattr(hook_records, "ANSWER_S", 0.2)
            monkeypatch.setattr(bus_config, "credentials_from", lambda environ: time.sleep(5))
        hook_records._opened.cache_clear()
        begun = time.monotonic()
        with pytest.raises(StoreError) as refused:
            hook_records.follow().get("probe")
        assert time.monotonic() - begun < 4
        assert not hook_records._recently(url), refused.value
        with pytest.raises(StoreError, match="refused this session's login less than 15 s ago"):
            hook_records.follow().get("probe")
        monkeypatch.setenv("AGENTIHOOKS_BUS_CREDENTIALS", "another")
        with pytest.raises(StoreError) as other:
            hook_records.follow().get("probe")
        assert "less than 15 s ago" not in str(other.value)
    finally:
        hook_records._opened.cache_clear()
        process.terminate()
        process.wait(10)


@pytest.mark.feature("hooks-follow-the-records")
def test_a_hook_reads_a_login_key_from_its_own_bucket(
    door: Counted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events.record_names import LOGIN_BUCKET, LOGIN_ROOT
    from scripts.inbox.record_client import BUCKET, StoreClient
    from scripts.inbox.record_store import Answering
    from scripts.storage.errors import Changed

    both = Answering(door.bus, BUCKET, LOGIN_BUCKET)
    both.logins.provision()
    key = f"{LOGIN_ROOT}:probe"
    StoreClient(lambda: both).set(key, "kept apart")
    for name, value in settings(door.url, tmp_path).items():
        monkeypatch.setenv(name, value)
    hook_records._opened.cache_clear()
    client = hook_records.follow()
    try:
        assert client.get(key) == "kept apart"
        assert isinstance(client.store.records.logins, hook_records.Brief)
        with client.pipeline() as pipe:
            pipe.watch(key)
            assert pipe.get(key) == "kept apart"
            StoreClient(lambda: both).set(key, "changed")
            pipe.multi()
            pipe.set(key, "overwritten")
            with pytest.raises(Changed):
                pipe.execute()
        assert client.get(key) == "changed"
    finally:
        client.store.records.bus.close()
        hook_records._opened.cache_clear()
