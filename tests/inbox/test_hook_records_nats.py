"""Hooks and the hive's heartbeat follow the swarm's keys to NATS, and a hook never waits long for them."""

import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from redis.exceptions import ConnectionError as Unreachable

from hooks.context import claim_watch
from scripts.inbox import hook_records
from scripts.swarm import hook_redis
from scripts.swarm.hook_redis import client as hook_client
from scripts.swarm.keyspace import ROOT
from tests.events.nats_server import running

pytestmark = pytest.mark.wall_clock

CHECKOUT = Path(__file__).resolve().parents[2]
CLAIM = f"{ROOT}:swarm:sw:claim:t1"
NAME = "engineer@a1b2c3-0004"
HOOK = """
import os
from scripts.swarm import hook_redis
print(hook_redis.client().get(os.environ["PROBE"]))
"""


def settings(url: str) -> dict[str, str]:
    """The environment of a process that has the records switched on and a Redis that is gone."""
    return {
        "AGENTIHOOKS_SWARM_STORE": "records",
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": url,
        "AGENTIHOOKS_SWARM_REDIS_URL": "redis://127.0.0.1:1/0",
    }


@pytest.fixture(autouse=True)
def the_hooks_own_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every other test gets the store's client in its place."""
    monkeypatch.setattr(hook_redis, "client", hook_client)
    monkeypatch.setattr(hook_redis, "_clients", {})


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import BUCKET
    from scripts.inbox.records import Records

    with running(tmp_path_factory.mktemp("hooks") / "nats") as found:
        bus = open_bus(BusConfig(backend="nats", url=found))
        Records(bus, BUCKET).provision()
        bus.close()
        yield found


@pytest.fixture
def switched_on(url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The bucket every process of the swarm shares, with its gate open on NATS."""
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import BUCKET, GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    for name, value in settings(url).items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AGENTIHOOKS_HIVE_REDIS_URL", raising=False)
    monkeypatch.setattr(hook_redis, "_clients", {})
    hook_records._opened.cache_clear()
    bus = open_bus(BusConfig(backend="nats", url=url))
    records = Answering(bus, BUCKET)
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    yield StoreClient(None, lambda: records)
    bus.close()


@pytest.mark.feature("hooks-follow-the-records")
def test_a_hook_process_reads_the_keys_on_nats_without_redis(url: str, switched_on: Any) -> None:
    switched_on.set("probe", "seen")
    done = subprocess.run(
        [sys.executable, "-c", HOOK],
        cwd=CHECKOUT,
        env={**os.environ, **settings(url), "PROBE": "probe"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert (done.stdout.strip(), done.returncode) == ("seen", 0), done.stderr[-2000:]


@pytest.mark.feature("hooks-follow-the-records")
def test_a_worker_keeps_the_claim_that_names_it_on_nats(switched_on: Any) -> None:
    switched_on.set(CLAIM, NAME, px=60_000)
    assert claim_watch._holder(os.environ, None, "sw", "t1") == NAME
    switched_on.set(CLAIM, "somebody else", px=60_000)
    assert claim_watch._holder(os.environ, None, "sw", "t1") == "somebody else"


@pytest.mark.feature("hooks-follow-the-records")
def test_a_held_gate_refuses_a_hook_at_once_and_loses_no_claim(switched_on: Any) -> None:
    from redis.exceptions import ConnectionError as Unreachable

    from scripts.inbox.record_client import GATE, HELD, ON_REDIS

    switched_on.store.records.run(lambda step: step.put(GATE, f"{HELD} {ON_REDIS} mover".encode()))
    begun = time.monotonic()
    with pytest.raises(Unreachable, match="are moving"):
        hook_redis.client()
    assert claim_watch._holder(os.environ, None, "sw", "t1") is None
    assert time.monotonic() - begun < 2


@pytest.fixture
def held_hook(switched_on: Any) -> Any:
    from scripts.inbox.record_client import GATE, HELD, ON_REDIS

    switched_on.store.records.run(lambda step: step.put(GATE, f"{HELD} {ON_REDIS} mover".encode()))
    return hook_records.follow(None)


@pytest.mark.feature("hooks-follow-the-records")
def test_a_hook_pipeline_refuses_a_held_gate_at_once(held_hook: Any, switched_on: Any) -> None:
    begun = time.monotonic()
    with pytest.raises(Unreachable, match="are moving"):
        with held_hook.pipeline() as pipe:
            pipe.set("held-probe", "changed")
            pipe.execute()
    assert time.monotonic() - begun < 2
    assert switched_on.store.read([("get", ("held-probe",), {})]) == [None]


@pytest.mark.feature("hooks-follow-the-records")
def test_a_hook_transaction_refuses_a_held_gate_at_once(held_hook: Any) -> None:
    callback = Mock()
    begun = time.monotonic()
    with pytest.raises(Unreachable, match="are moving"):
        held_hook.transaction(callback, "held-probe")
    assert time.monotonic() - begun < 2
    callback.assert_not_called()


@pytest.mark.feature("hooks-follow-the-records")
def test_a_hook_lock_refuses_a_held_gate_at_once(held_hook: Any, switched_on: Any) -> None:
    begun = time.monotonic()
    with pytest.raises(Unreachable, match="are moving"):
        held_hook.lock("held-probe")
    assert time.monotonic() - begun < 2
    assert switched_on.store.read([("get", ("held-probe",), {})]) == [None]


@pytest.mark.feature("hooks-follow-the-records")
def test_a_nats_that_never_answers_holds_a_hook_for_a_moment_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from redis.exceptions import RedisError

    with socket.create_server(("127.0.0.1", 0)) as silent:
        held: list[socket.socket] = []
        threading.Thread(target=lambda: held.append(silent.accept()[0]), daemon=True).start()
        for name, value in settings(f"nats://127.0.0.1:{silent.getsockname()[1]}").items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(hook_redis, "_clients", {})
        begun = time.monotonic()
        with pytest.raises(RedisError):
            hook_redis.client()
        with pytest.raises(RedisError):
            hook_redis.client()
        assert time.monotonic() - begun < 2


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("hook", [True, False])
def test_a_reader_that_goes_on_without_the_keys_finds_them_on_nats(
    switched_on: Any, monkeypatch: pytest.MonkeyPatch, hook: bool
) -> None:
    from scripts.swarm import hook_process, store

    monkeypatch.setattr(hook_process, "active", hook)
    store._pooled_client.cache_clear()
    switched_on.set("probe", "seen")
    assert store.shared_client().get("probe") == "seen"
    store._pooled_client.cache_clear()
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", "nats://127.0.0.1:1")
    assert store.shared_client() is None


@pytest.mark.feature("hooks-follow-the-records")
def test_the_private_store_opens_when_redis_is_gone(switched_on: Any) -> None:
    import redis

    from scripts.swarm_v2.herdr import publications

    def gone(url: str, **options: Any) -> Any:
        return redis.Redis(host="127.0.0.1", port=1, decode_responses=True)

    def lookup(host: str, port: int, type: int) -> list[Any]:
        return [(socket.AF_INET, type, 6, "", ("10.10.30.207", port))]

    switched_on.set("probe", "seen")
    environ = {"AGENTIHOOKS_SWARM_REDIS_URL": "rediss://swarm.homeofanton.com/0"}
    assert publications.connect(environ, lookup, gone).redis.get("probe") == "seen"


@pytest.mark.feature("hooks-follow-the-records")
def test_a_hook_without_nats_settings_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    from redis.exceptions import ConnectionError as Unreachable

    monkeypatch.delenv("AGENTIHOOKS_BUS", raising=False)
    with pytest.raises(Unreachable, match="no NATS settings"):
        hook_records.follow(None).get("probe")


@pytest.fixture(params=["", "memory"])
def saved_login(
    request: pytest.FixtureRequest, url: str, switched_on: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    """The file of the saved root login, for a plain terminal and for a ledger container, whose bus is in memory."""
    from scripts.hive import root_bus

    switched_on.set("probe", "seen")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_BUS", request.param)
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", "nats://127.0.0.1:1")
    saved = tmp_path / root_bus.FOLDER / root_bus.ENV_FILE
    saved.parent.mkdir()
    saved.write_text(f"AGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL={url}\nAGENTIHOOKS_BUS_BIND=1\n")
    return saved


def opened_by(way: str) -> Any:
    from scripts.inbox.record_client import StoreClient, open_records

    return hook_records.follow(None) if way == "hook" else StoreClient(None, open_records)


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("way", ["hook", "process"])
def test_the_saved_root_login_opens_the_store_and_nothing_else(saved_login: Path, way: str) -> None:
    from scripts.events.config import BusConfig
    from scripts.inbox import bus

    before = dict(os.environ)
    assert opened_by(way).get("probe") == "seen"
    assert dict(os.environ) == before
    assert BusConfig.from_environ().backend == "memory"
    assert bus.feed_for(None, NAME) is None


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("way", ["hook", "process"])
@pytest.mark.parametrize("broken", ["missing", "unreadable"])
def test_without_a_saved_root_login_the_error_stays(saved_login: Path, way: str, broken: str) -> None:
    saved_login.unlink()
    if broken == "unreadable":
        saved_login.write_bytes(b"\xff\xfe")
    with pytest.raises(Unreachable, match="no NATS settings"):
        opened_by(way).get("probe")


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("way", ["hook", "process"])
def test_a_login_of_the_process_wins_over_the_saved_one(
    saved_login: Path, url: str, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    saved_login.write_text("AGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL=nats://127.0.0.1:1\n")
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", url)
    assert opened_by(way).get("probe") == "seen"


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("switched", [True, False])
def test_the_hives_clients_follow_the_keys_when_switched_on(monkeypatch: pytest.MonkeyPatch, switched: bool) -> None:
    import redis

    from scripts.hive import daemon
    from scripts.inbox.record_client import StoreClient

    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE", "records" if switched else "")
    clients = daemon.clients(redis.Redis(host="127.0.0.1", port=1, decode_responses=True))
    assert [isinstance(client, StoreClient) for client in clients] == [switched] * 2
    assert [client.connection_pool.connection_kwargs["port"] for client in clients] == [1, 1]
