"""A close naming a fresh session check the host's package lacks is judged by the checks the live service lists."""

import http.server
import json
import threading
import urllib.request
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.feature_checks import register
from scripts.swarm import fresh_proof
from scripts.swarm import store as swarm_store
from scripts.swarm_ledger import ledger_server, ledger_tasks, request_metrics
from scripts.swarm_ledger.api import mutations, resources
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from tests.joined_server import JoinedServer
from tests.swarm.test_fresh_proof import PR, fix, redis
from tests.swarm_ledger.ledger_page import served as served_page
from tests.swarm_ledger.test_task_update_narrow_write import LARGE, large, services

NEWER = "check-of-a-newer-release"
NOWHERE = "check-nobody-registered"
WAITING = "waits for a session started after its release"


class Service:
    def __init__(self, url: str) -> None:
        self.url = url
        self.asked: list[str] = []
        self.status = 200
        self.body: Any = {"data": [NEWER]}


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> Iterator[Service]:
    class Names(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            found.asked.append(self.path)
            self.send_response(found.status)
            self.end_headers()
            self.wfile.write(json.dumps(found.body).encode())

        def log_message(self, format: str, *args: Any) -> None:
            pass

    httpd = JoinedServer(("127.0.0.1", 0), Names)
    found = Service(f"http://127.0.0.1:{httpd.server_address[1]}")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("AGENTIHOOKS_HOSTED_LEDGER_URL", found.url)
    monkeypatch.setattr(fresh_proof, "SERVED", {}, raising=False)
    yield found
    httpd.shutdown()
    httpd.server_close()


REFUSED = "a fix closes only on a registered fresh session check"


@pytest.mark.feature("fresh-check-judged-by-service")
@pytest.mark.parametrize("setting", ["AGENTIHOOKS_HOSTED_LEDGER_URL", "SWARM_URL"])
def test_a_check_only_the_service_knows_waits_for_its_receipt_and_closes_on_it(
    service: Service, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_HOSTED_LEDGER_URL")
    monkeypatch.setenv(setting, f"{service.url}/")
    store = redis()
    task = fix(fresh_check=NEWER)
    assert NEWER not in fresh_proof.CHECKS
    assert WAITING in fresh_proof.require(store, "s", task)
    assert json.loads(store.hget(fresh_proof.PENDING, "s/t1")) == {
        "slug": "s",
        "task": "t1",
        "check": NEWER,
        "pr_url": PR,
    }
    failed = {"passed": False, "check": NEWER, "pr_url": PR, "started_ms": 2, "published_ms": 1}
    store.hset(fresh_proof.RECEIPTS, "s/t1", json.dumps(failed))
    assert WAITING in fresh_proof.require(store, "s", task)
    store.hset(fresh_proof.RECEIPTS, "s/t1", json.dumps({**failed, "passed": True}))
    assert fresh_proof.require(store, "s", task) == ""
    assert service.asked == ["/api/v1/fresh-checks"]


@pytest.mark.feature("fresh-check-judged-by-service")
@pytest.mark.parametrize("status", [200, 404])
def test_a_check_neither_knows_is_refused_with_the_same_words(
    service: Service, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    service.status = status
    monkeypatch.setattr(fresh_proof, "_read", lambda path: {"type": "file"})
    store = redis()
    refusal = fresh_proof.require(store, "s", fix(fresh_check=NOWHERE))
    assert refusal.startswith(REFUSED) and f"{NOWHERE} is not in this build yet" in refusal
    assert store.hlen(fresh_proof.PENDING) == 0
    assert service.asked == ["/api/v1/fresh-checks"]


@pytest.mark.feature("fresh-check-judged-by-service")
def test_a_known_or_missing_check_asks_nobody(service: Service) -> None:
    assert WAITING in fresh_proof.require(redis(), "s", fix())
    assert fresh_proof.require(redis(), "s", fix(fresh_check="")).startswith(REFUSED)
    assert service.asked == []


@pytest.mark.feature("fresh-check-judged-by-service")
@pytest.mark.parametrize(("status", "body"), [(503, {}), (200, {"error": "x"}), (200, {"data": NEWER})])
def test_an_unanswered_ask_registers_nothing_and_says_so(service: Service, status: int, body: Any) -> None:
    service.status, service.body = status, body
    store = redis()
    refusal = fresh_proof.require(store, "s", fix(fresh_check=NEWER))
    assert f"did not say whether it knows the fresh session check {NEWER}" in refusal
    assert store.hlen(fresh_proof.PENDING) == 0


@pytest.mark.feature("fresh-check-judged-by-service")
def test_a_ledger_close_asks_the_service_before_it_takes_the_ledger_lock(
    service: Service, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = redis()
    monkeypatch.setattr(swarm_store, "connect", lambda environ=None: swarm_store.RedisStore(store))
    repository = large(tmp_path, tasks=5)
    document = repository.export_document(LARGE)
    next(task for task in document["tasks"] if task["id"] == "t2").update(change="fix", repairs="x", fresh_check=NEWER)
    repository.import_document(LARGE, document, replace=True)
    asked: list[tuple[int, int]] = []
    write = SQLiteLedgerRepository.apply_ops

    def locked(self: SQLiteLedgerRepository, *args: Any, **kwargs: Any) -> Any:
        before = len(service.asked)
        at, names = fresh_proof.SERVED[service.url]
        fresh_proof.SERVED[service.url] = (at - 45, names)
        written = write(self, *args, **kwargs)
        asked.append((before, len(service.asked)))
        return written

    monkeypatch.setattr(SQLiteLedgerRepository, "apply_ops", locked)

    def close() -> dict[str, Any]:
        guard = resources.resource_revision(repository.read(LARGE, "tasks/t2"), "tasks/t2")
        op = {"op": "task_update", "id": uuid.uuid4().hex, "by": "swarm", "item": "tasks/t2"}
        op["fields"] = cast(Any, {"state": "done", "pr_url": PR})
        payload = {"operation_id": uuid.uuid4().hex, "ops": [op], "guards": {"tasks/t2": guard}}
        return mutations.apply(services(repository, []), LARGE, "", payload)

    assert any(WAITING in warning for warning in close()["_meta"]["warnings"])
    assert asked == [(1, 1)]
    good = {"passed": True, "check": NEWER, "pr_url": PR, "started_ms": 2, "published_ms": 1}
    store.hset(fresh_proof.RECEIPTS, f"{LARGE}/t2", json.dumps(good))
    assert close()["rejected"] == []
    assert asked == [(1, 1), (2, 2)]


@pytest.mark.feature("fresh-check-judged-by-service")
def test_only_a_closing_fix_is_asked_about(service: Service) -> None:
    doc = {"tasks": [fix(fresh_check=NEWER), {"id": "t2"}]}
    others = [
        {"op": "task_update", "item": "tasks/t1", "fields": {"state": "pr"}},
        {"op": "task_update", "item": "tasks/t2", "fields": {"state": "done"}},
        {"op": "add", "item": "notes"},
    ]
    ledger_tasks.ask_checks("s", doc, others)
    assert service.asked == []
    ledger_tasks.ask_checks("s", doc, [{"op": "task_update", "item": "tasks/t1", "fields": {"state": "done"}}])
    assert service.asked == ["/api/v1/fresh-checks"]


@pytest.mark.feature("fresh-checks-own-files")
def test_a_close_lists_the_registered_checks_for_no_task(monkeypatch: pytest.MonkeyPatch) -> None:
    listed: list[object] = []
    monkeypatch.setattr(register, "iter_modules", lambda path: listed.append(path) or ())
    monkeypatch.setattr(fresh_proof, "CHECKS", register.Register())
    closing = [{"op": "task_update", "item": "tasks/t1", "fields": {"state": "done"}}]

    for task in ({"id": "t1"}, fix(fresh_check="fresh-receipt-rule")):
        ledger_tasks.ask_checks("s", {"tasks": [task]}, closing)

    assert listed == []


@pytest.mark.feature("fresh-check-judged-by-service")
def test_the_ledger_service_lists_the_checks_of_its_own_package() -> None:
    with served_page(ledger_server) as base, urllib.request.urlopen(f"{base}/api/v1/fresh-checks", timeout=5) as reply:
        assert json.loads(reply.read()) == {"data": sorted(fresh_proof.CHECKS)}
    assert request_metrics.route_name("/api/v1/fresh-checks") == "/api/v1/fresh-checks"


@pytest.mark.feature("merge-pass-refused-write")
def test_fresh_checks_ask_the_trusted_ledger_address_first(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import hosted_probe

    asked: list[str] = []

    def listed(url: str) -> frozenset[str]:
        asked.append(url)
        return frozenset({"trusted-check"})

    monkeypatch.setenv("LEDGER_URL", "https://trusted-ledger:8765/")
    monkeypatch.setattr(hosted_probe, "address", lambda: "https://public-ledger.example")
    monkeypatch.setattr(fresh_proof, "_listed", listed)
    monkeypatch.setattr(fresh_proof, "SERVED", {})
    assert fresh_proof.served() == frozenset({"trusted-check"})
    assert fresh_proof.served() == frozenset({"trusted-check"})
    assert asked == ["https://trusted-ledger:8765"]


@pytest.mark.feature("merge-pass-refused-write")
def test_fresh_checks_keep_the_public_fallback_without_a_trusted_address(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import hosted_probe

    asked: list[str] = []

    def listed(url: str) -> frozenset[str]:
        asked.append(url)
        return frozenset()

    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(hosted_probe, "address", lambda: "https://public-ledger.example")
    monkeypatch.setattr(fresh_proof, "_listed", listed)
    monkeypatch.setattr(fresh_proof, "SERVED", {})
    assert fresh_proof.served() == frozenset()
    assert asked == ["https://public-ledger.example"]
