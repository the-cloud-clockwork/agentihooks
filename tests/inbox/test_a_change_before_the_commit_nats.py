"""Another writer changes what a step of the swarm store read, after the read and before the commit, on NATS records."""

import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from scripts.events.bus import StateConflict
from scripts.events.redis_state import AtomicStateStore
from scripts.hub.claims import count_life
from scripts.hub.lifecycle import release_claim
from scripts.swarm import held_key, launch_endings
from scripts.swarm.store import RedisStore
from scripts.tick.adapters.records_redis import META, RedisRecords
from scripts.tick.ports.records import BLIND, FencedBatch, LeaseFence, RecordWrite, StaleLease
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

LIVES = ("counted", "lives", "pending")
NEVER_MS = 10**15


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("before-commit") / "nats") as found:
        yield found


@pytest.fixture
def client(url: str, request: pytest.FixtureRequest) -> Iterator[Any]:
    with opened(url, f"raced-{abs(hash(request.node.name))}") as records:
        yield records


def meanwhile(client: Any, change: Callable[[], object]) -> list[int]:
    """Make change once, when the next step read everything and is about to commit. The answer gets an entry for each
    commit that step tries."""
    records, tries = client.store.records, list[int]()
    commit = records.commit

    def late(step: Any) -> None:
        tries.append(len(tries) + 1)
        if len(tries) == 1:
            records.commit = commit
            change()
            records.commit = late
        commit(step)

    records.commit = late
    return tries


def lease(owner: str, epoch: int) -> FencedBatch:
    held = {"owner": owner, "epoch": epoch, "expires_at": NEVER_MS}
    return FencedBatch((RecordWrite("put", META, "lease", BLIND, held),))


@pytest.mark.feature("steps-raced-before-commit")
def test_a_controller_that_lost_its_lease_before_the_commit_writes_nothing(client: Any) -> None:
    port = RedisRecords(client, touched="shared")
    port.fenced_batch("sw", lease("one", 1))
    tries = meanwhile(client, lambda: port.fenced_batch("sw", lease("two", 2)))
    with pytest.raises(StaleLease):
        write = RecordWrite("put", "fences", "a", BLIND, 7)
        port.fenced_batch("sw", FencedBatch((write,), LeaseFence("one", 1, 1)))
    assert tries == [1]
    assert port.record("sw", "fences", "a") is None


@pytest.mark.feature("steps-raced-before-commit")
def test_a_fenced_batch_whose_answer_was_lost_is_stored_once(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from nats.errors import TimeoutError as BusTimeout

    port, records = RedisRecords(client, touched="shared"), client.store.records
    publish = records._publish

    async def lost(messages: Any, name: str) -> None:
        await publish(messages, name)
        raise BusTimeout

    monkeypatch.setattr(records, "_publish", lost)
    assert port.fenced_batch("sw", FencedBatch((RecordWrite("put", "fences", "a", 0, 7),))) == 1
    assert client.get(port.revision_key("sw")) == "1"
    assert client.xlen(port.log_key("sw")) == 1


@pytest.mark.feature("steps-raced-before-commit")
def test_two_deliveries_of_one_start_count_one_life(client: Any) -> None:
    start, answers = json.dumps(["e1", 1]), list[int]()
    tries = meanwhile(client, lambda: answers.append(count_life(client, LIVES, start, "t1", 0)))
    answers.append(count_life(client, LIVES, start, "t1", 0))
    assert answers == [1, 0]
    assert client.hgetall("lives") == {"t1": "1"}
    assert tries[0] == 1


@pytest.mark.feature("steps-raced-before-commit")
def test_a_claim_that_changes_hands_stays_with_its_new_holder(client: Any) -> None:
    client.set("claim", "one")
    meanwhile(client, lambda: client.set("claim", "two"))
    assert release_claim(client, "claim", "one") == 0
    assert client.get("claim") == "two"


@pytest.mark.feature("steps-raced-before-commit")
def test_a_write_of_another_document_only_makes_the_step_run_again(client: Any) -> None:
    states = AtomicStateStore(client, "documents")
    mine, other = states.create("a", b"1"), states.create("b", b"1")
    tries = meanwhile(client, lambda: states.update("b", b"2", other))
    written = states.update("a", b"2", mine)
    assert tries == [1, 2]
    held = {key: states.get(key) for key in ("a", "b")}
    assert {key: found and found.value for key, found in held.items()} == {"a": b"2", "b": b"2"}
    assert held["a"] is not None and held["a"].revision == written > other + 1


@pytest.mark.feature("steps-raced-before-commit")
def test_a_write_of_the_same_document_refuses_the_later_one(client: Any) -> None:
    states = AtomicStateStore(client, "documents")
    held = states.create("a", b"1")
    meanwhile(client, lambda: states.update("a", b"first", held))
    with pytest.raises(StateConflict):
        states.update("a", b"second", held)
    found = states.get("a")
    assert found is not None and found.value == b"first"


@pytest.mark.feature("steps-raced-before-commit")
def test_a_renewal_that_races_a_takeover_loses_the_lock(client: Any) -> None:
    assert held_key.take(client, "lock", "one", 60_000)

    def takeover() -> None:
        client.delete("lock")
        assert held_key.take(client, "lock", "two", 60_000)

    meanwhile(client, takeover)
    assert not held_key.take(client, "lock", "one", 60_000)
    assert client.get("lock") == "two"


@pytest.mark.feature("steps-raced-before-commit")
def test_a_real_ending_written_meanwhile_is_not_turned_into_a_refusal(client: Any) -> None:
    store = RedisStore(client)
    key = store.key("sw", launch_endings.ENDINGS)
    meanwhile(client, lambda: client.hset(key, "e1", json.dumps({"reason": "ended"})))
    launch_endings.record_refusal(store, "sw", "e1", "refused", 3)
    assert launch_endings.terminal(store, "sw", "e1")
