"""A session gets the whole text of a seat cron once, then one line per firing until the text changes or is compacted."""

from typing import Any

import pytest

import hooks.context.inbox_delivery as delivery
from hooks import hook_manager
from scripts.inbox import channel
from scripts.inbox.store import InboxStore, Item, now_ms

pytestmark = pytest.mark.unit

BODY = "read the last tick pass, the controller, the held spawns and the host room, then act on what is stale. " * 3
CHECK = "Ledger work check (seat cron): " + BODY
LINE = "Seat cron due now: Ledger work check."


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> InboxStore:
    from tests.store_double import StoreDouble

    store = InboxStore(StoreDouble())
    monkeypatch.setattr(delivery, "connect", lambda environ=None: store)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "bob")
    return store


def _fire(store: InboxStore, text: str = CHECK) -> Item:
    return InboxStore(store.redis, scheduler_cron=True).send("master seat crons", "bob", text)


def _seen(store: InboxStore, session: str = "s1") -> str:
    """What one tool call of the session is shown, and the next one then confirms."""
    shown = delivery.pending_context(session)
    store.confirm_shown("bob", now_ms() + 1)
    return shown


@pytest.mark.feature("seat-cron-text-once")
def test_the_first_firing_is_whole_and_each_later_one_is_one_line_with_the_command_for_the_text(
    store: InboxStore,
) -> None:
    _fire(store)
    assert CHECK in _seen(store)
    for _ in range(3):
        item = _fire(store)
        shown = _seen(store)
        assert LINE in shown and BODY not in shown
        assert f"agentihooks msg read {item.id}" in shown
        assert f"agentihooks msg close {item.id}" in shown
        assert (store.get(item.id).state, store.get(item.id).text) == ("confirmed", CHECK)


@pytest.mark.feature("seat-cron-text-once")
def test_a_changed_text_is_whole_once_and_the_other_crons_keep_their_line(store: InboxStore) -> None:
    changed = CHECK + "Then read the queue."
    _fire(store)
    _seen(store)
    _fire(store, changed)
    assert changed in _seen(store)
    _fire(store, changed)
    _fire(store)
    shown = _seen(store)
    assert shown.count(LINE) == 2 and BODY not in shown


@pytest.mark.feature("seat-cron-text-once")
def test_a_new_occupant_gets_the_whole_text_first(store: InboxStore) -> None:
    for _ in range(2):
        _fire(store)
        _seen(store)
    _fire(store)
    assert CHECK in _seen(store, "s2")
    _fire(store)
    assert LINE in _seen(store, "s2")


@pytest.mark.feature("seat-cron-text-once")
def test_a_compaction_brings_the_whole_text_once_more(store: InboxStore) -> None:
    _fire(store)
    _seen(store)
    hook_manager.on_pre_compact({"session_id": "s1", "agent_id": "helper"})
    _fire(store)
    assert LINE in _seen(store)
    hook_manager.on_pre_compact({"session_id": "s1"})
    _fire(store)
    assert CHECK in _seen(store)
    _fire(store)
    assert LINE in _seen(store)


@pytest.mark.feature("seat-cron-text-once")
def test_a_whole_text_the_session_never_confirmed_is_whole_again(store: InboxStore) -> None:
    first = _fire(store)
    assert CHECK in delivery.pending_context("s1")
    store.requeue(first.id, "bob", "never shown")
    assert CHECK in delivery.pending_context("s1")
    store.settle(first.id, first.sender, "done", "replaced by the next one of its cron")
    _fire(store)
    assert CHECK in _seen(store)
    _fire(store)
    assert LINE in _seen(store)


@pytest.mark.feature("seat-cron-text-once")
def test_mail_of_agents_and_of_the_operator_and_a_short_cron_text_are_never_shortened(store: InboxStore) -> None:
    for sender in ("alice", "operator"):
        for _ in range(2):
            store.send(sender, "bob", CHECK)
            assert CHECK in _seen(store)
    for _ in range(2):
        _fire(store, "email check")
        assert "email check" in _seen(store)


@pytest.mark.feature("seat-cron-text-once")
def test_a_store_that_fails_on_the_record_gives_the_text_whole(
    store: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import StoreSilent

    def silent(*args: Any) -> None:
        raise StoreSilent("no answer")

    _fire(store)
    _seen(store)
    _fire(store)
    monkeypatch.setattr(store.redis, "hget", silent)
    assert CHECK in delivery.pending_context("s1")
    monkeypatch.setattr(store.redis, "delete", silent)
    hook_manager.on_pre_compact({"session_id": "s1"})


@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.usefixtures("mcp_sdk")
@pytest.mark.feature("seat-cron-text-once")
def test_the_channel_pushes_the_line_for_a_repeated_firing(store: InboxStore) -> None:
    import anyio

    sent: list[dict[str, Any]] = []

    class Session:
        async def send(self, message: Any) -> None:
            sent.append(message.message.params)

    store.session_id = "s1"
    pushed, items = channel.Pushed(), list[Item]()
    for _ in range(2):
        items.append(_fire(store))
        anyio.run(channel._deliver, store, "bob", Session(), pushed)  # pyright: ignore[reportPrivateUsage]
        store.confirm_shown("bob", now_ms() + 1)
    assert sent[0]["content"] == CHECK
    assert sent[1]["content"].startswith(LINE) and BODY not in sent[1]["content"]
    assert sent[1]["meta"]["item_id"] == items[1].id
