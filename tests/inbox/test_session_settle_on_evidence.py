"""A plain session address is withdrawn only by a host whose own session registry saw that session end."""

from typing import Any

import pytest

from scripts.inbox import addresses, wake
from scripts.inbox.store import InboxStore

W = 300_000
BUILDERS = ["s-261216-222901", "antoncore-gate-tests", "a8658015-5d0f-4c6e-9d57-6f0c3f2b9a11"]


@pytest.fixture
def inbox() -> InboxStore:
    import fakeredis

    return InboxStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))


def _registry(monkeypatch: pytest.MonkeyPatch, rows: dict[str, dict[str, Any]]) -> None:
    monkeypatch.setattr("scripts.inbox.addresses.get_active_sessions", lambda **kwargs: rows)


def _tick(inbox: InboxStore, item: Any) -> list[str]:
    return wake.maintenance(inbox, "proof", [], item.created_at + W, W)


@pytest.mark.feature("inbox-session-settle-on-evidence")
@pytest.mark.parametrize("address", BUILDERS)
def test_a_session_this_host_never_registered_keeps_its_item(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _registry(monkeypatch, {})
    item = inbox.send("slave@323133-0145", address, "Order for a builder on another host")
    assert _tick(inbox, item) == []
    assert inbox.get(item.id).state == "pending"


@pytest.mark.feature("inbox-session-settle-on-evidence")
@pytest.mark.parametrize("status", ["dead", "closed", "superseded", "handed_off"])
def test_a_session_this_host_saw_end_loses_its_item(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    _registry(monkeypatch, {"sid-1": {"name": "builder", "status": status}})
    named, by_id = (inbox.send("slave@323133-0145", address, "Order") for address in ("builder", "sid-1"))
    assert sorted(_tick(inbox, by_id)) == sorted(
        f"closed message {item.id}: recipient no longer resolves" for item in (named, by_id)
    )
    assert inbox.get(named.id).reason == "cancelled: recipient no longer resolves: builder"
    assert inbox.get(by_id.id).state == "cancelled"


@pytest.mark.feature("inbox-session-settle-on-evidence")
def test_a_name_an_alive_session_still_carries_keeps_its_item(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = {"old": {"name": "builder", "status": "superseded"}, "new": {"name": "builder", "status": "alive"}}
    _registry(monkeypatch, rows)
    named, old = (inbox.send("slave@323133-0145", address, "Order") for address in ("builder", "old"))
    assert _tick(inbox, old) == [f"closed message {old.id}: recipient no longer resolves"]
    assert inbox.get(named.id).state == "pending"


@pytest.mark.feature("inbox-session-settle-on-evidence")
def test_a_suspect_session_is_no_evidence(inbox: InboxStore, monkeypatch: pytest.MonkeyPatch) -> None:
    _registry(monkeypatch, {"sid-1": {"name": "builder", "status": "suspect"}})
    item = inbox.send("slave@323133-0145", "builder", "Order")
    assert _tick(inbox, item) == []
    assert inbox.get(item.id).state == "pending"


@pytest.mark.feature("inbox-session-settle-on-evidence")
@pytest.mark.parametrize("address", ["proof-eng-7", "proof-master-1", "eng-9@proof"])
def test_an_address_the_shared_store_decides_still_settles(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _registry(monkeypatch, {})
    item = inbox.send("slave@323133-0145", address, "Order for a swarm name nobody holds")
    assert _tick(inbox, item) == [f"closed message {item.id}: recipient no longer resolves"]
    assert inbox.get(item.id).state == "cancelled"


@pytest.mark.feature("inbox-session-settle-on-evidence")
def test_the_host_settles_the_pending_mail_of_sessions_it_saw_end(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = {
        "gone-id": {"name": "gone", "status": "closed"},
        "old": {"name": "builder", "status": "dead"},
        "new": {"name": "builder", "status": "alive"},
        "agent-id": {"name": "proof-eng-7", "status": "dead"},
    }
    _registry(monkeypatch, rows)
    gone, by_id, kept, shown, swarm_name = (
        inbox.send("slave@323133-0145", address, "Order")
        for address in ("gone", "gone-id", "builder", "gone", "proof-eng-7")
    )
    inbox.deliver(shown.id, "gone")
    due = swarm_name.created_at + W
    assert sorted(addresses.settle_ended(inbox, False, due, W)) == sorted([gone.id, by_id.id])
    assert {inbox.get(item.id).state for item in (gone, by_id, kept)} == {"pending"}
    assert sorted(addresses.settle_ended(inbox, True, due, W)) == sorted([gone.id, by_id.id])
    assert inbox.get(gone.id).reason == "cancelled: recipient no longer resolves: gone"
    assert inbox.history(by_id.id)[-1]["by"] == "swarm"
    assert (inbox.get(kept.id).state, inbox.get(shown.id).state) == ("pending", "delivered")
    assert inbox.get(swarm_name.id).state == "pending"
    assert addresses.settle_ended(inbox, True, due, W) == []


@pytest.mark.feature("inbox-session-settle-on-evidence")
def test_the_host_leaves_mail_younger_than_the_window(inbox: InboxStore, monkeypatch: pytest.MonkeyPatch) -> None:
    _registry(monkeypatch, {"gone-id": {"name": "gone", "status": "closed"}})
    item = inbox.send("slave@323133-0145", "gone", "Order sent while the session was closed")
    assert addresses.settle_ended(inbox, True, item.created_at + W - 1, W) == []
    assert inbox.get(item.id).state == "pending"
    assert addresses.settle_ended(inbox, True, item.created_at + W, W) == [item.id]
