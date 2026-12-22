from typing import Any

import pytest

from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import RedisStore
from scripts.swarm.tick import tick
from scripts.swarm_ledger.repository import bin_storage
from tests.swarm.test_lifetime import idle_master
from tests.swarm.test_tick import FakeLedger, FakeRuntime
from tests.swarm.test_tick import store as store


class ClosedLedger(FakeLedger):
    def state(self, slug: str) -> dict[str, Any]:
        return {**super().state(slug), "closed_at": 5}


@pytest.fixture
def closed_inboxes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from scripts.inbox import exits

    seen: list[str] = []
    monkeypatch.setattr(exits, "close_swarm", lambda inbox, slug: seen.append(slug))
    return seen


def test_a_closed_ledger_stays_where_it_is_once_its_swarm_stopped(store: RedisStore, closed_inboxes: list[str]) -> None:
    store.update("sw", state="stopped")
    rt = FakeRuntime()
    actions = tick("sw", store, ClosedLedger([]), rt, 10)
    assert rt.closed_spaces == ["sw"]
    assert closed_inboxes == ["sw"]
    assert not [action for action in actions if "bin" in action]
    assert "sw" not in bin_storage.entries()


def test_a_closed_swarm_keeps_its_inbox_until_its_master_left(store: RedisStore, closed_inboxes: list[str]) -> None:
    _, rt = idle_master(store, "stopped")
    tick("sw", store, ClosedLedger([]), rt, 10)
    assert closed_inboxes == []


def test_reopen_takes_a_ledger_out_of_the_bin(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import storage

    storage.default().create("sw", {"title": "t", "overview": "o", "phases": [{"title": "p"}]})
    calls: list[object] = []
    client = LedgerClient()

    def call(slug: str, ops: Any = None) -> dict[str, Any]:
        calls.append(ops[0]["op"])
        return {}

    monkeypatch.setattr(client, "_call", call)
    monkeypatch.setattr(bin_storage, "restore", lambda slug: calls.append(("restore", slug)))
    client.reopen("sw", "operator")
    assert calls == ["reopen", ("restore", "sw")]
