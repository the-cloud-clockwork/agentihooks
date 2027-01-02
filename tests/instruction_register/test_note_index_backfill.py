import json
from collections.abc import Sequence

import pytest

from scripts.inbox.seats import LEARNED_WRITE_ATTEMPTS, SeatMemory
from scripts.instruction_register import swarm
from scripts.instruction_register.gateway import ChatJudge, GatewayEmbedder, GatewayReranker
from scripts.instruction_register.model import Candidate, Instruction, Vector
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm_sources import note_namespace

SEAT = "eng-1@probe"


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> tuple[SeatMemory, list[str]]:
    from tests.store_double import StoreDouble

    calls: list[str] = []

    def embed(self: GatewayEmbedder, text: str) -> Vector:
        calls.append(text)
        return (1.0, 0.0)

    def rerank(self: GatewayReranker, text: str, candidates: Sequence[Candidate], k: int) -> tuple[Candidate, ...]:
        return tuple(sorted(candidates, key=lambda item: item.instruction.ref != "100")[:k])

    def judge(self: ChatJudge, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        return ()

    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", "test-only")
    monkeypatch.setattr(GatewayEmbedder, "embed", embed)
    monkeypatch.setattr(GatewayReranker, "rerank", rerank)
    monkeypatch.setattr(ChatJudge, "judge", judge)
    memory = SeatMemory(StoreDouble())
    entries = [
        json.dumps({"text": f"old {number}", "occupant": "writer", "at": number, "maturity": "note"})
        for number in range(1, 101)
    ]
    entries.append(json.dumps({"text": "incoming", "occupant": "writer", "at": 101, "maturity": "note"}))
    memory.redis.rpush(memory.key(SEAT, "learned"), *entries)
    memory.redis.sadd(memory.learned_index("probe"), SEAT)
    return memory, calls


@pytest.mark.feature("note-write-bounded-index")
def test_a_write_with_a_hundred_missing_notes_embeds_at_most_six(notes: tuple[SeatMemory, list[str]]) -> None:
    memory, calls = notes
    swarm.register_note(memory, SEAT, 101)
    assert len(calls) <= 6
    assert "incoming" in calls
    assert "101" in RedisVectorStore(memory.redis).references(note_namespace(SEAT))


@pytest.mark.feature("note-write-bounded-index")
def test_independent_filling_drains_the_saved_backlog(notes: tuple[SeatMemory, list[str]]) -> None:
    memory, calls = notes
    swarm.register_note(memory, SEAT, 101)
    before = len(calls)
    assert swarm.fill_notes(memory, "probe") == ()
    assert len(RedisVectorStore(memory.redis).references(note_namespace(SEAT))) == 101
    assert len(calls) > before
    assert swarm.fill_notes(memory, "probe") == ()
    assert len(calls) == 101


@pytest.mark.feature("note-write-bounded-index")
def test_all_indexed_notes_remain_available_for_supersession(
    notes: tuple[SeatMemory, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    memory, calls = notes
    RedisVectorStore(memory.redis).put(note_namespace(SEAT), Instruction("100", "old 100"), (1.0, 0.0))

    def judge(self: ChatJudge, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        return tuple(item.instruction.ref for item in candidates if item.instruction.ref == "100")

    monkeypatch.setattr(ChatJudge, "judge", judge)
    assert swarm.register_note(memory, SEAT, 101) == (100,)
    assert len(calls) <= 6
    assert "retired" in memory.learned(SEAT)[99]
    assert "100" not in RedisVectorStore(memory.redis).references(note_namespace(SEAT))


@pytest.mark.feature("note-write-bounded-index")
def test_failed_embeddings_leave_every_note_for_the_next_fill(
    notes: tuple[SeatMemory, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    memory, _ = notes
    original = GatewayEmbedder.embed

    def unavailable(self: GatewayEmbedder, text: str) -> Vector:
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(GatewayEmbedder, "embed", unavailable)
    swarm.register_note(memory, SEAT, 101)
    assert swarm.fill_notes(memory, "probe")
    assert len(memory.learned(SEAT)) == 101
    assert all("retired" not in item for item in memory.learned(SEAT))
    monkeypatch.setattr(GatewayEmbedder, "embed", original)
    assert swarm.fill_notes(memory, "probe") == ()
    assert len(RedisVectorStore(memory.redis).references(note_namespace(SEAT))) == 101


@pytest.mark.feature("note-write-bounded-index")
def test_retirement_during_embedding_does_not_restore_the_vector(
    notes: tuple[SeatMemory, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    memory, _ = notes
    original = GatewayEmbedder.embed

    def retire(self: GatewayEmbedder, text: str) -> Vector:
        if text == "old 1":
            memory.retire(SEAT, 1, "writer", "no longer applies", 200)
        return original(self, text)

    monkeypatch.setattr(GatewayEmbedder, "embed", retire)
    assert swarm.fill_notes(memory, "probe") == ()
    assert "retired" in memory.learned(SEAT)[0]
    assert "1" not in RedisVectorStore(memory.redis).references(note_namespace(SEAT))


@pytest.mark.feature("note-write-bounded-index")
def test_a_note_list_changed_during_the_write_is_read_again_and_indexed(
    notes: tuple[SeatMemory, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    memory, _ = notes
    original, writes = RedisVectorStore.put, list[str]()

    def put(self: RedisVectorStore, namespace: str, instruction: Instruction, vector: Vector) -> None:
        writes.append(instruction.ref)
        if writes == ["1"]:
            memory.retire(SEAT, 2, "writer", "no longer applies", 200)
        original(self, namespace, instruction, vector)

    monkeypatch.setattr(RedisVectorStore, "put", put)
    assert swarm.fill_notes(memory, "probe") == ()
    assert writes[:3] == ["1", "1", "3"]
    indexed = RedisVectorStore(memory.redis).references(note_namespace(SEAT))
    assert "1" in indexed and "2" not in indexed


@pytest.mark.feature("note-write-bounded-index")
def test_a_note_list_that_keeps_changing_leaves_the_note_unindexed_and_says_so(
    notes: tuple[SeatMemory, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    memory, _ = notes
    original, attempts = RedisVectorStore.put, list[int]()

    def put(self: RedisVectorStore, namespace: str, instruction: Instruction, vector: Vector) -> None:
        if instruction.ref == "1":
            attempts.append(1)
            memory.retire(SEAT, 1 + len(attempts), "writer", "no longer applies", 200)
        original(self, namespace, instruction, vector)

    monkeypatch.setattr(RedisVectorStore, "put", put)
    (failed,) = swarm.fill_notes(memory, "probe")
    assert failed.instruction.ref == "1" and failed.failed_stages == ("store",)
    assert "kept changing" in failed.reason
    assert len(attempts) == LEARNED_WRITE_ATTEMPTS
    assert "1" not in RedisVectorStore(memory.redis).references(note_namespace(SEAT))
