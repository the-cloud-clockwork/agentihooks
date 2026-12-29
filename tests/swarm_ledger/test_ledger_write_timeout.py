"""A hosted ledger write waits as long as the server may hold it on the ledger writer lock."""

import pytest

from scripts.swarm_ledger import ledger
from scripts.swarm_ledger.repository import postgres

ADD = {"op": "add", "id": "a1", "by": "eng", "item": "chat", "text": "hello"}


class Answering:
    def snapshot(self, slug: str) -> dict:
        return {"read": slug}

    def mutate(self, slug: str, ops: list) -> dict:
        return {"wrote": slug, "ops": ops}

    def request(self, slug: str, path: str) -> dict:
        return {"data": {"resource": path}}


@pytest.fixture
def timeouts(monkeypatch: pytest.MonkeyPatch) -> list:
    seen = []

    def client(slug: str, timeout: float = -1.0) -> Answering:
        seen.append((slug, timeout))
        return Answering()

    monkeypatch.setattr(ledger, "client", client)
    return seen


@pytest.mark.feature("ledger-write-timeout")
def test_a_write_waits_past_the_server_writer_lock_budget(timeouts: list) -> None:
    assert ledger.request("ledger", [ADD]) == {"wrote": "ledger", "ops": [ADD]}
    assert timeouts == [("ledger", 40)]
    assert ledger.WRITE_TIMEOUT == postgres.LOCK_TRIES * postgres.LOCK_WAIT + ledger.REQUEST_TIMEOUT


@pytest.mark.feature("ledger-write-timeout")
def test_an_empty_operation_list_is_still_a_write(timeouts: list) -> None:
    assert ledger.request("ledger", []) == {"wrote": "ledger", "ops": []}
    assert timeouts == [("ledger", 40)]


@pytest.mark.feature("ledger-write-timeout")
def test_a_whole_read_waits_the_export_limit(timeouts: list) -> None:
    assert ledger.request("ledger") == {"read": "ledger"}
    assert timeouts == [("ledger", 30)]
    assert ledger.EXPORT_TIMEOUT == 30


@pytest.mark.feature("ledger-write-timeout")
def test_a_single_resource_read_keeps_the_request_timeout(timeouts: list) -> None:
    assert ledger.resource("ledger", "metadata") == {"resource": "metadata"}
    assert timeouts == [("ledger", 10)]
    assert ledger.REQUEST_TIMEOUT == 10


@pytest.mark.feature("ledger-write-timeout")
def test_an_explicit_timeout_wins_for_a_read(timeouts: list) -> None:
    assert ledger.request("ledger", timeout=2) == {"read": "ledger"}
    assert timeouts == [("ledger", 2)]


@pytest.mark.feature("ledger-write-timeout")
def test_an_explicit_timeout_wins_for_a_write(timeouts: list) -> None:
    assert ledger.request("ledger", [ADD], timeout=2) == {"wrote": "ledger", "ops": [ADD]}
    assert timeouts == [("ledger", 2)]
