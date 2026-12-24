"""The pending mail of many agents read together is what each one's own read gives."""

from typing import Any

import pytest

from scripts.inbox.store import InboxError, InboxStore

pytestmark = pytest.mark.unit


@pytest.fixture
def inbox() -> InboxStore:
    import fakeredis

    return InboxStore(fakeredis.FakeRedis(decode_responses=True))


def seated(inbox: InboxStore, number: int) -> str:
    name = inbox.names.next("sw", "eng")
    inbox.seats.occupy(f"eng-{number}@sw", name, 1)
    return name


@pytest.mark.feature("swarm-status-batched-agent-reads")
def test_mail_to_a_name_an_alias_and_a_held_seat_reads_together_as_it_does_alone(inbox: InboxStore) -> None:
    inbox.names.mint_code("sw", "sw", ".")
    inbox.send("sender", "sw-eng-90", "to an old name")
    held, left, silent = (seated(inbox, number) for number in (1, 2, 3))
    inbox.names.alias("sw-eng-90", held)
    for address in (held, "eng-1@sw", left, "eng-2@sw"):
        inbox.send("sender", address, f"to {address}")
    inbox.seats.record_exit(left, "eng-2@sw", "exited")
    names = [held, "sw-eng-90", left, silent, "nobody"]
    reached = inbox.reached(names)
    assert reached == {
        held: [held, "sw-eng-90", "eng-1@sw"],
        "sw-eng-90": [held, "sw-eng-90", "eng-1@sw"],
        left: [left],
        silent: [silent, "eng-3@sw"],
        "nobody": ["nobody"],
    }
    together = inbox.pending_mail_of(reached)
    assert {name: len(items) for name, items in together.items()} == dict(zip(names, (3, 3, 1, 0, 0)))
    assert together == {name: inbox.pending_mail(name) for name in names}


@pytest.mark.feature("swarm-status-batched-agent-reads")
def test_no_names_reach_no_address_and_hold_no_mail(inbox: InboxStore) -> None:
    assert inbox.reached([]) == {}
    assert inbox.pending_mail_of({}) == {}


@pytest.mark.feature("swarm-status-batched-agent-reads")
def test_aliases_that_keep_moving_are_refused_and_one_move_is_read_again(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox.names.mint_code("sw", "sw", ".")
    name = seated(inbox, 1)
    moves = [f"sw-eng-{number}" for number in range(90, 95)]
    names: Any = inbox.names
    read = names.aliases_each

    def moving(owners: list[str]) -> dict[str, list[str]]:
        found = read(owners)
        if moves:
            names.alias(moves.pop(), name)
        return found

    monkeypatch.setattr(names, "aliases_each", moving)
    with pytest.raises(InboxError, match="changed meanwhile"):
        inbox.reached([name])
    del moves[1:]
    assert inbox.reached([name]) == {name: [name, *names.aliases(name), "eng-1@sw"]}
    assert len(names.aliases(name)) == 4
