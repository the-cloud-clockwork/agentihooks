"""On the bus an inbox read asks the names store only for names that may have an alias, and for each of them once."""

from collections.abc import Iterator
from typing import Any

import pytest

from scripts.events import memory
from scripts.events.config import BusConfig
from scripts.inbox import seen
from scripts.inbox.store import InboxStore
from scripts.swarm import name_state, naming

pytestmark = pytest.mark.unit

NAME = "engineer@abcdef-0001"
SEAT = "eng-1@sw"


class Asked:
    """The keys a store was asked for, in order."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self.keys: list[str] = []

    def get(self, key: str) -> Any:
        self.keys.append(key)
        return self.store.get(key)

    def get_many(self, keys: list[str]) -> list[Any]:
        self.keys += keys
        return self.store.get_many(keys)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.store, name)

    def of(self, kind: str, part: str) -> int:
        return self.keys.count(name_state.state_key(kind, part))


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> Iterator[Asked]:
    opened = memory.open_bus(BusConfig())
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "bus")
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")
    found = Asked(opened.state(name_state.BUCKET))
    monkeypatch.setattr(name_state, "_OPENED", {name_state.BUCKET: found})
    yield found
    opened.close()


@pytest.fixture
def store(asked: Asked) -> InboxStore:
    from tests.store_double import StoreDouble

    return InboxStore(StoreDouble())


@pytest.mark.feature("inbox-name-lookups")
@pytest.mark.parametrize("name", [NAME, SEAT])
def test_no_alias_is_asked_for_a_name_that_can_have_none(asked: Asked, name: str) -> None:
    names = naming.NameRegistry(None)
    assert names.resolve(name) == name
    assert names.resolve_many([name]) == {name: name}
    assert names.revisions(("alias", name)) == ()
    assert asked.keys == []


@pytest.mark.feature("inbox-name-lookups")
def test_the_other_names_of_a_list_are_still_asked_for(asked: Asked) -> None:
    names = naming.NameRegistry(None)
    names.names_state.amend("alias", "s-1", lambda _: NAME, lambda _: None)
    asked.keys.clear()
    assert names.resolve_many([NAME, "s-1", "s-2"]) == {NAME: NAME, "s-1": NAME, "s-2": "s-2"}
    assert asked.keys == [name_state.state_key("alias", "s-1"), name_state.state_key("alias", "s-2")]


@pytest.mark.feature("inbox-name-lookups")
@pytest.mark.parametrize("name", [NAME, SEAT])
def test_a_name_that_is_never_asked_for_cannot_become_an_alias(asked: Asked, name: str) -> None:
    names = naming.NameRegistry(None, mint=lambda: "123456")
    names.mint_code("sw", "sw", "/repo")
    new = names.next("sw", "eng")
    with pytest.raises(naming.NamingError, match=f"^registered name {name} cannot be an alias$"):
        names.alias(name, new)
    assert names.aliases(new) == []


@pytest.mark.feature("inbox-name-lookups")
def test_an_inbox_read_asks_for_the_alias_list_and_once_more_to_see_that_it_stood(
    asked: Asked, store: InboxStore
) -> None:
    item = store.send("operator", NAME, "review my branch")
    asked.keys.clear()
    assert [mail.id for mail in store.pending_mail(NAME)] == [item.id]
    assert asked.of("alias", NAME) == 0
    assert asked.of("aliases-of", NAME) == 2
    assert len(asked.keys) == 2


@pytest.mark.feature("inbox-name-lookups")
def test_a_seen_mark_of_an_agent_asks_the_names_store_nothing(asked: Asked, store: InboxStore) -> None:
    asked.keys.clear()
    assert seen.SeenMarks(store.redis).mark(NAME, "sw:7:note") is True
    assert seen.SeenMarks(store.redis).mark(NAME, "sw:7:note") is False
    assert asked.keys == []


@pytest.mark.feature("inbox-name-lookups")
def test_an_inbox_read_on_the_bus_watches_no_key_from_before_the_names_store(
    store: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.record_client import StorePipeline

    watched: list[str] = []
    real = StorePipeline.watch

    def watch(self: StorePipeline, *names: str) -> bool:
        watched.extend(names)
        return real(self, *names)

    monkeypatch.setattr(StorePipeline, "watch", watch)
    assert store.names.watched("alias", "s-1") == []
    assert store.pending_mail(NAME) == []
    assert store.reached([NAME, "s-1"]) == {NAME: [NAME], "s-1": ["s-1"]}
    assert [key for key in watched if key.startswith(naming.PREFIX)] == []


@pytest.mark.feature("inbox-name-lookups")
def test_an_exit_and_the_occupancy_it_ended_are_read_together(
    store: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.seats.occupy(SEAT, NAME, at=1)
    assert store.seats.left(NAME, SEAT) is False
    store.seats.record_exit(NAME, SEAT, "done")
    alone: list[str] = []
    monkeypatch.setattr(store.seats, "exit_of", alone.append)
    monkeypatch.setattr(store.seats, "occupant", alone.append)
    assert store.seats.left(NAME, SEAT) is True
    assert alone == []
