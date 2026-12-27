"""A process that would open a fresh store stops while the volume of an older chart's own Redis is still there."""

import json
import ssl
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox.record_client import BUCKET, GATE, LOGIN_BUCKET, ON_RECORDS, StoreClient, open_records
from scripts.inbox.record_store import Answering
from scripts.storage.errors import StoreError, StoreGone
from scripts.swarm_v2.kubernetes.client import KubeHttp
from tests.events.nats_server import running
from tests.joined_server import JoinedServer

pytestmark = [
    pytest.mark.wall_clock,
    pytest.mark.xdist_group("nats-inbox"),
]
CLAIM = "data-swarm-agentihooks-swarm-redis-0"
ASKED = ("GET", f"/api/v1/namespaces/apps/persistentvolumeclaims/{CLAIM}")
MOVE = ("release 2.17.1581", "scripts.inbox.records_move", "docs/getting-started/kubernetes-quick-start.md")


@dataclass
class Cluster:
    """A stand in Kubernetes API: it answers every call with one status and keeps what it was asked."""

    status: int = 404
    asked: list[tuple[str, str]] = field(default_factory=list)


@pytest.fixture
def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Cluster]:
    held = Cluster()

    class Api(BaseHTTPRequestHandler):
        def answer(self) -> None:
            held.asked.append((self.command, self.path))
            body = json.dumps({"kind": "PersistentVolumeClaim" if held.status == 200 else "Status"}).encode()
            self.send_response(held.status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_DELETE = do_PATCH = do_PUT = do_POST = answer

        def log_message(self, format: str, *args: Any) -> None:
            return

    token = tmp_path / "token"
    token.write_text("stand-in")
    with JoinedServer(("127.0.0.1", 0), Api) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(KubeHttp, "in_cluster", lambda *_: KubeHttp(address, token, ssl.create_default_context()))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield held
        server.shutdown()


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """An empty NATS server, in a process set up the way the chart sets up the one that may open the store."""
    state: Any = import_module("scripts.events.state")
    for name in ("REDIS_URL", "AGENTIHOOKS_SWARM_REDIS_URL", "AGENTIHOOKS_HIVE_REDIS_URL"):
        monkeypatch.delenv(name, raising=False)
    with running(tmp_path / "nats") as url:
        for name, value in {
            "AGENTIHOOKS_BUS": "nats",
            "AGENTIHOOKS_BUS_URL": url,
            "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
            "AGENTIHOOKS_SWARM_OLD_VOLUME": f"apps/{CLAIM}",
            "AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks"),
        }.items():
            monkeypatch.setenv(name, value)
        state._root.cache_clear()
        yield url
        state._root.cache_clear()


def seen(url: str) -> Answering:
    """The same store as another process sees it, which creates nothing."""
    return Answering(open_bus(BusConfig(backend="nats", url=url, provision=False)), BUCKET, LOGIN_BUCKET)


def gate(url: str) -> bytes | None:
    try:
        return seen(url).get(GATE).value
    except StoreGone:
        return None


def moved(url: str) -> None:
    """The store as the move leaves it: the buckets made, a key in them and the gate opened last."""
    records = Answering(open_bus(BusConfig(backend="nats", url=url)), BUCKET, LOGIN_BUCKET)
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    StoreClient(lambda: records).set("agentihooks:swarm:moved", "kept")


@pytest.mark.feature("stack-starts-on-records")
def test_an_empty_store_beside_the_old_volume_is_refused_with_the_move_and_its_page(
    server: str, cluster: Cluster
) -> None:
    cluster.status = 200
    with pytest.raises(StoreError) as refused:
        StoreClient(open_records).get("agentihooks:swarm:any")
    assert [text for text in (*MOVE, CLAIM) if text not in str(refused.value)] == []
    assert gate(server) is None
    assert set(cluster.asked) == {ASKED}


@pytest.mark.feature("stack-starts-on-records")
def test_the_refusal_ends_once_the_keys_are_moved(server: str, cluster: Cluster) -> None:
    cluster.status = 200
    client = StoreClient(open_records)
    with pytest.raises(StoreError):
        client.get("agentihooks:swarm:moved")
    moved(server)
    assert client.get("agentihooks:swarm:moved") == "kept"


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("status", [401, 403, 500, 503])
def test_an_api_that_gives_no_clear_answer_opens_nothing(server: str, cluster: Cluster, status: int) -> None:
    cluster.status = status
    with pytest.raises(StoreGone, match=f"cannot tell.*{CLAIM}.*{status}"):
        StoreClient(open_records).get("agentihooks:swarm:any")
    assert gate(server) is None
    cluster.status = 404
    assert StoreClient(open_records).get("agentihooks:swarm:any") is None


@pytest.mark.feature("stack-starts-on-records")
def test_a_process_with_no_way_to_the_api_opens_nothing(server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    with pytest.raises(StoreGone, match=f"cannot tell.*{CLAIM}"):
        StoreClient(open_records).get("agentihooks:swarm:any")
    assert gate(server) is None


@pytest.mark.feature("stack-starts-on-records")
def test_a_fresh_install_opens_its_store(server: str, cluster: Cluster) -> None:
    StoreClient(open_records).set("agentihooks:swarm:first", "kept")
    assert cluster.asked == [ASKED]
    assert gate(server) == ON_RECORDS.encode()
    assert StoreClient(lambda: seen(server)).get("agentihooks:swarm:first") == "kept"


@pytest.mark.feature("stack-starts-on-records")
def test_an_install_whose_keys_are_moved_starts_beside_the_old_volume(server: str, cluster: Cluster) -> None:
    cluster.status = 200
    moved(server)
    assert StoreClient(open_records).get("agentihooks:swarm:moved") == "kept"
    assert cluster.asked == []


@pytest.mark.feature("stack-starts-on-records")
def test_an_install_that_names_a_redis_gets_the_refusal_it_had(
    server: str, cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster.status = 200
    monkeypatch.delenv("AGENTIHOOKS_SWARM_STORE", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_REDIS_URL", "redis://keys.example:6379/0")
    with pytest.raises(StoreGone, match="this process names a Redis for the swarm's keys"):
        StoreClient(open_records).get("agentihooks:swarm:any")
    assert cluster.asked == []
    assert gate(server) is None
