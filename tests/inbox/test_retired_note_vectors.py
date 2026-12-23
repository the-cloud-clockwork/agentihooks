import argparse
import json
from collections.abc import Sequence
from typing import Any

import pytest

from scripts.inbox.seats import LEARNED_WRITE_ATTEMPTS, SeatError, SeatMemory
from scripts.instruction_register.gateway import ChatJudge, GatewayEmbedder, GatewayReranker
from scripts.instruction_register.model import Candidate, Instruction, Registration, Vector
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm import unindex_notes
from scripts.swarm import learned_cli
from scripts.swarm.store import RedisStore

SEAT = "eng-1@probe"
OTHER = "eng-2@probe"
TWO_AT_SIGNS = "eng@3@probe"


@pytest.fixture
def client() -> Any:
    from fakeredis import FakeRedis

    return FakeRedis(decode_responses=True)


@pytest.fixture(autouse=True)
def gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    def embed(self: GatewayEmbedder, text: str) -> Vector:
        return (1.0, 0.0)

    def rerank(self: GatewayReranker, text: str, candidates: Sequence[Candidate], k: int) -> tuple[Candidate, ...]:
        return tuple(candidates[:k])

    def judge(self: ChatJudge, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        return ()

    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", "test-only")
    monkeypatch.delenv("AGENTIHOOKS_SEAT_LEARNED_CAP", raising=False)
    monkeypatch.setattr(GatewayEmbedder, "embed", embed)
    monkeypatch.setattr(GatewayReranker, "rerank", rerank)
    monkeypatch.setattr(ChatJudge, "judge", judge)


def namespace(address: str) -> str:
    return f"swarm:probe:seat:{address}"


def seed(client: Any, address: str, notes: list[dict[str, Any]]) -> None:
    memory = SeatMemory(client)
    client.rpush(memory.key(address, "learned"), *(json.dumps(note) for note in notes))
    store = RedisVectorStore(client)
    for number, note in enumerate(notes, 1):
        instruction = Instruction(str(number), note["text"])
        store.put(namespace(address), instruction, (1.0, 0.0))
        store.checkpoint(namespace(address), Registration(instruction, (1.0, 0.0), (), True, "stored"))


def note(text: str, maturity: str = "note", **fields: Any) -> dict[str, Any]:
    return {"occupant": "o", "text": text, "at": 1, "maturity": maturity, **fields}


def vectors(client: Any, address: str) -> set[int]:
    return {int(ref) for ref in RedisVectorStore(client).references(namespace(address))}


def checkpoints(client: Any, address: str) -> set[int]:
    store = RedisVectorStore(client)
    count = client.llen(SeatMemory(client).key(address, "learned"))
    return {number for number in range(1, count + 1) if store.registration(namespace(address), str(number))}


def indexed(client: Any, address: str) -> tuple[set[int], set[int]]:
    return vectors(client, address), checkpoints(client, address)


def conflicting(client: Any, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    from redis.exceptions import WatchError

    factory = client.pipeline
    attempts: list[int] = []

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = factory(*args, **kwargs)

        def execute(*values: Any, **options: Any) -> Any:
            attempts.append(1)
            raise WatchError("forced conflict")

        monkeypatch.setattr(pipe, "execute", execute)
        return pipe

    monkeypatch.setattr(client, "pipeline", pipeline)
    return attempts


@pytest.mark.feature("retired-note-vectors-dropped")
def test_retire_drops_the_note_vector_and_checkpoint_without_reindex(client: Any) -> None:
    seed(client, SEAT, [note("one"), note("two"), note("three")])
    seed(client, OTHER, [note("other one"), note("other two")])
    memory = SeatMemory(client)
    memory.retire(SEAT, 2, "master", "stale", 5)
    assert indexed(client, SEAT) == ({1, 3}, {1, 3})
    assert indexed(client, OTHER) == ({1, 2}, {1, 2})
    notes = memory.learned(SEAT)
    assert [entry["text"] for entry in notes] == ["one", "two", "three"]
    assert notes[1]["retired"] == {"by": "master", "reason": "stale", "at": 5}


@pytest.mark.feature("retired-note-vectors-dropped")
def test_retire_command_drops_the_note_vector_and_checkpoint(client: Any) -> None:
    seed(client, SEAT, [note("one"), note("two")])
    args = argparse.Namespace(number=1, reason="stale", successor=2)
    learned_cli.retire(RedisStore(client), SEAT, "master", args, 7)
    assert indexed(client, SEAT) == ({2}, {2})
    assert SeatMemory(client).learned(SEAT)[0]["retired"]["successor"] == 2


@pytest.mark.feature("retired-note-vectors-dropped")
def test_learning_over_the_cap_drops_only_the_cap_victim_and_indexes_the_new_note(client: Any) -> None:
    seed(client, SEAT, [note("canon", "canon"), *(note(f"lesson {i}") for i in range(200))])
    seed(client, OTHER, [note("other")])
    memory = SeatMemory(client)
    assert memory.learn(SEAT, "new", "newest because current", 9) == (202, ())
    assert memory.learned(SEAT)[1]["retired"]["by"] == "cap"
    held, kept = indexed(client, SEAT)
    assert held == set(range(1, 203)) - {2}
    assert kept == held
    assert indexed(client, OTHER) == ({1}, {1})


@pytest.mark.feature("retired-note-vectors-dropped")
def test_zero_cap_drops_every_retired_note_and_keeps_canon(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "0")
    seed(client, SEAT, [note("canon", "canon"), note("plain")])
    seed(client, OTHER, [note("other")])
    memory = SeatMemory(client)
    assert memory.learn(SEAT, "new", "data because measured", 9, "data") == (3, ())
    assert ["retired" in entry for entry in memory.learned(SEAT)] == [False, True, True]
    assert indexed(client, SEAT) == ({1}, {1})
    assert indexed(client, OTHER) == ({1}, {1})


@pytest.mark.feature("retired-note-vectors-dropped")
def test_prune_drops_exactly_the_newly_retired_vectors_and_checkpoints(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "1")
    seed(client, SEAT, [note("one"), note("canon", "canon"), note("two"), note("three")])
    seed(client, OTHER, [note("other one"), note("other two")])
    memory = SeatMemory(client)
    assert memory.prune("probe", 9) == {OTHER: 1, SEAT: 2}
    assert indexed(client, SEAT) == ({2, 4}, {2, 4})
    assert indexed(client, OTHER) == ({2}, {2})
    assert memory.prune("probe", 10) == {OTHER: 0, SEAT: 0}
    assert indexed(client, SEAT) == ({2, 4}, {2, 4})


@pytest.mark.feature("retired-note-vectors-dropped")
def test_a_retire_refused_by_conflicting_writers_keeps_every_vector(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(client, SEAT, [note("one"), note("two")])
    attempts = conflicting(client, monkeypatch)
    with pytest.raises(SeatError, match="kept changing"):
        SeatMemory(client).retire(SEAT, 1, "master", "stale", 5)
    assert len(attempts) == LEARNED_WRITE_ATTEMPTS
    assert indexed(client, SEAT) == ({1, 2}, {1, 2})


@pytest.mark.feature("retired-note-vectors-dropped")
def test_a_cap_write_refused_by_conflicting_writers_keeps_every_vector(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "1")
    seed(client, SEAT, [note("one"), note("two")])
    conflicting(client, monkeypatch)
    with pytest.raises(SeatError, match="kept changing"):
        SeatMemory(client).learn(SEAT, "new", "newest because current", 9)
    assert indexed(client, SEAT) == ({1, 2}, {1, 2})


@pytest.mark.feature("retired-note-vectors-dropped")
def test_refused_retirements_keep_every_vector(client: Any) -> None:
    retired = {"by": "master", "reason": "old", "at": 1}
    seed(client, SEAT, [note("one"), note("two", retired=retired)])
    memory = SeatMemory(client)
    with pytest.raises(SeatError, match="already retired"):
        memory.retire(SEAT, 2, "master", "again", 5)
    with pytest.raises(SeatError, match="needs a reason"):
        memory.retire(SEAT, 1, "master", " ", 5)
    with pytest.raises(SeatError, match="no learned note 3"):
        memory.retire(SEAT, 1, "master", "stale", 5, successor=3)
    assert indexed(client, SEAT) == ({1, 2}, {1, 2})


@pytest.mark.feature("retired-note-vectors-dropped")
def test_writes_that_retire_nothing_keep_every_vector(client: Any) -> None:
    retired = {"by": "master", "reason": "old", "at": 1}
    seed(client, SEAT, [note("one", "insight"), note("two", retired=retired), note("three", retired=retired)])
    memory = SeatMemory(client)
    memory.demote(SEAT, 1, "data", "master", "one incident", 5)
    memory.rerecord(SEAT, 2, retired, {"by": "master", "reason": "rewritten", "at": 6})
    memory.restore(SEAT, 3, "master", "still holds", 7, retired)
    assert indexed(client, SEAT) == ({1, 2, 3}, {1, 2, 3})


@pytest.mark.feature("retired-note-vectors-dropped")
def test_a_vector_store_failure_surfaces_and_leaves_the_note_live(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(client, SEAT, [note("one")])

    def refused(self: RedisVectorStore, namespace: str, ref: str) -> None:
        raise RuntimeError("vector store refused the delete")

    monkeypatch.setattr(RedisVectorStore, "delete", refused)
    with pytest.raises(RuntimeError, match="vector store refused the delete"):
        SeatMemory(client).retire(SEAT, 1, "master", "stale", 5)
    assert "retired" not in SeatMemory(client).learned(SEAT)[0]
    assert indexed(client, SEAT) == ({1}, {1})


@pytest.mark.feature("retired-note-vectors-dropped")
def test_a_vector_store_failure_during_cap_retirement_surfaces_and_writes_nothing(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "1")
    seed(client, SEAT, [note("one"), note("two")])

    def refused(self: RedisVectorStore, namespace: str, ref: str) -> None:
        raise RuntimeError("vector store refused the delete")

    monkeypatch.setattr(RedisVectorStore, "delete", refused)
    memory = SeatMemory(client)
    with pytest.raises(RuntimeError, match="vector store refused the delete"):
        memory.learn(SEAT, "new", "newest because current", 9)
    with pytest.raises(RuntimeError, match="vector store refused the delete"):
        memory.prune("probe", 10)
    assert [entry["text"] for entry in memory.learned(SEAT)] == ["one", "two"]
    assert all("retired" not in entry for entry in memory.learned(SEAT))
    assert indexed(client, SEAT) == ({1, 2}, {1, 2})
    assert not client.exists(f"{memory.learned_index('probe')}:prune")


@pytest.mark.feature("retired-note-vectors-dropped")
def test_unindex_notes_drops_exactly_the_named_notes_of_one_seat(client: Any) -> None:
    seed(client, SEAT, [note("one"), note("two"), note("three")])
    seed(client, OTHER, [note("other one"), note("other two"), note("other three")])
    seed(client, TWO_AT_SIGNS, [note("first"), note("second")])
    unindex_notes(client, SEAT, (1, 3))
    unindex_notes(client, TWO_AT_SIGNS, (1,))
    assert indexed(client, SEAT) == ({2}, {2})
    assert indexed(client, OTHER) == ({1, 2, 3}, {1, 2, 3})
    assert indexed(client, TWO_AT_SIGNS) == ({2}, {2})
