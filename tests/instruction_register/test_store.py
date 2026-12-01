import json
from collections.abc import Iterator
from dataclasses import replace
from typing import cast
from unittest.mock import Mock, call

import pytest

import scripts.instruction_register.vectors as vectors
from scripts.instruction_register.fakes import MemoryVectorStore
from scripts.instruction_register.model import Candidate, Instruction, Registration
from scripts.instruction_register.ports import VectorStore
from scripts.instruction_register.redis_store import HashClient, RedisVectorStore
from scripts.swarm.keyspace import ROOT


@pytest.fixture(params=["memory", "redis-text", "redis-bytes"])
def store(request: pytest.FixtureRequest) -> Iterator[VectorStore]:
    import fakeredis

    if request.param == "memory":
        yield MemoryVectorStore()
    else:
        client = fakeredis.FakeRedis(decode_responses=request.param == "redis-text")
        yield RedisVectorStore(cast(HashClient, client))
        client.close()


@pytest.mark.feature("instruction-register-engine")
def test_nearest_orders_by_cosine_and_returns_at_most_k(store: VectorStore) -> None:
    store.put("seat", Instruction("opposite", "opposite"), (-1.0, 0.0))
    store.put("seat", Instruction("diagonal", "diagonal"), (1.0, 1.0))
    store.put("seat", Instruction("orthogonal", "orthogonal"), (0.0, 4.0))
    store.put("seat", Instruction("identical", "identical"), (3.0, 0.0))

    nearest = store.nearest("seat", (1.0, 0.0), 3)

    assert [item.instruction.ref for item in nearest] == ["identical", "diagonal", "orthogonal"]
    assert [item.score for item in nearest] == pytest.approx([1.0, 0.7071067811865475, 0.0])
    assert store.nearest("seat", (1.0, 0.0), 10)[-1].score == -1.0


@pytest.mark.feature("instruction-register-engine")
def test_namespace_and_ref_separators_do_not_collide(store: VectorStore) -> None:
    store.put("seat:a", Instruction("b:c", "first"), (1.0, 0.0))
    store.put("seat:a:b", Instruction("c", "second"), (0.0, 1.0))
    store.put("seat%3Aa", Instruction("b:c", "third"), (-1.0, 0.0))

    assert store.nearest("seat:a", (1.0, 0.0), 10) == (Candidate(Instruction("b:c", "first"), 1.0),)
    assert store.nearest("seat:a:b", (0.0, 1.0), 10) == (Candidate(Instruction("c", "second"), 1.0),)
    assert store.nearest("seat%3Aa", (-1.0, 0.0), 10) == (Candidate(Instruction("b:c", "third"), 1.0),)
    assert store.nearest("missing", (1.0, 0.0), 10) == ()


@pytest.mark.feature("instruction-register-engine")
def test_replacing_and_deleting_one_ref_preserves_other_namespaces(store: VectorStore) -> None:
    store.put("seat", Instruction("ref", "old"), (1.0, 0.0))
    store.put("culture", Instruction("ref", "other"), (0.0, 1.0))
    store.put("seat", Instruction("ref", "new"), (0.0, 1.0))

    assert store.nearest("seat", (0.0, 1.0), 2) == (Candidate(Instruction("ref", "new"), 1.0),)
    store.delete("seat", "ref")
    store.delete("seat", "ref")
    store.delete("missing", "ref")
    assert store.nearest("seat", (1.0, 0.0), 2) == ()
    assert store.nearest("culture", (0.0, 1.0), 2) == (Candidate(Instruction("ref", "other"), 1.0),)


@pytest.mark.feature("instruction-register-engine")
def test_delete_drops_the_checkpoint_with_the_vector(store: VectorStore) -> None:
    completed = Registration(Instruction("ref", "text"), (1.0, 0.0), (), completed=True)
    store.put("seat", Instruction("ref", "text"), (1.0, 0.0))
    store.checkpoint("seat", completed)
    store.checkpoint("seat", replace(completed, instruction=Instruction("kept", "text")))
    store.checkpoint("culture", completed)

    store.delete("seat", "ref")

    assert store.registration("seat", "ref") is None
    assert store.nearest("seat", (1.0, 0.0), 10) == ()
    assert store.registration("seat", "kept") == replace(completed, instruction=Instruction("kept", "text"))
    assert store.registration("culture", "ref") == completed


@pytest.mark.feature("instruction-register-engine")
def test_redis_delete_drops_the_checkpoint_before_the_vector() -> None:
    client = Mock()

    RedisVectorStore(cast(HashClient, client)).delete("team/seat", "ref")

    key = f"{ROOT}:instruction-register:team%2Fseat"
    assert client.mock_calls == [call.hdel(f"{key}:registrations", "ref"), call.hdel(key, "ref")]


@pytest.mark.parametrize("k", [0, -1])
@pytest.mark.feature("instruction-register-engine")
def test_nonpositive_limit_returns_no_rows(store: VectorStore, k: int) -> None:
    store.put("seat", Instruction("ref", "text"), (1.0, 0.0))
    assert store.nearest("seat", (1.0, 0.0), k) == ()
    assert store.nearest("seat", (1.0,), k) == ()


@pytest.mark.feature("instruction-register-engine")
def test_zero_norm_vectors_score_zero_and_ties_sort_by_ref(store: VectorStore) -> None:
    store.put("seat", Instruction("z", "zero"), (0.0, 0.0))
    store.put("seat", Instruction("b", "same b"), (1.0, 0.0))
    store.put("seat", Instruction("a", "same a"), (1.0, 0.0))

    assert [item.instruction.ref for item in store.nearest("seat", (1.0, 0.0), 10)] == ["a", "b", "z"]
    assert store.nearest("seat", (1.0, 0.0), 10)[-1].score == 0.0
    assert [item.score for item in store.nearest("seat", (0.0, 0.0), 10)] == [0.0, 0.0, 0.0]


@pytest.mark.feature("instruction-register-engine")
def test_mismatched_dimensions_are_reported(store: VectorStore) -> None:
    store.put("seat", Instruction("ref", "text"), (1.0, 0.0))
    with pytest.raises(ValueError, match="zip"):
        store.nearest("seat", (1.0,), 1)


@pytest.mark.feature("instruction-register-engine")
def test_checkpoints_keep_selection_completion_and_namespace_separate_from_vectors(store: VectorStore) -> None:
    judged = (Instruction("a", "a text"), Instruction("b", "b text"))
    pending = Registration(Instruction("ref", "new"), (0.25, 0.75), judged, reason="selection reason")
    completed = Registration(Instruction("ref", "other"), (1.0, 0.0), (), completed=True)

    assert store.registration("seat:a", "ref") is None
    store.checkpoint("seat:a", pending)
    store.checkpoint("seat%3Aa", completed)
    assert store.registration("seat:a", "ref") == pending
    assert store.registration("seat%3Aa", "ref") == completed
    assert store.registration("seat:a", "missing") is None
    assert store.registration("missing", "ref") is None
    assert store.nearest("seat:a", (1.0, 0.0), 10) == ()

    store.checkpoint("seat:a", completed)
    assert store.registration("seat:a", "ref") == completed


@pytest.mark.feature("instruction-register-engine")
@pytest.mark.parametrize("decode", [False, True])
def test_redis_checkpoint_survives_adapter_reconstruction(decode: bool) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=decode)
    checkpoint = Registration(
        Instruction("ref", "new"),
        (0.5, 0.5),
        (Instruction("old", "old text"),),
        reason="selection: private; store: embedded stage",
        failed_stages=("selection",),
    )
    first = RedisVectorStore(cast(HashClient, client))
    first.checkpoint("seat", checkpoint)

    second = RedisVectorStore(cast(HashClient, client))

    assert second.registration("seat", "ref") == checkpoint
    client.close()


@pytest.mark.feature("instruction-register-engine")
def test_redis_checkpoint_in_the_earlier_refs_shape_reads_as_completed_without_superseded_entries() -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    legacy = {"text": "new", "vector": [0.5, 0.5], "refs": ["old"], "completed": False, "reason": "kept"}
    client.hset(f"{ROOT}:instruction-register:seat:registrations", "ref", json.dumps(legacy))

    assert RedisVectorStore(cast(HashClient, client)).registration("seat", "ref") == Registration(
        Instruction("ref", "new"), (0.5, 0.5), (), completed=True, reason="kept"
    )
    client.close()


@pytest.mark.feature("instruction-stage-boundaries")
@pytest.mark.parametrize("legacy_refs", [False, True])
def test_legacy_checkpoint_error_text_does_not_define_stages(legacy_refs: bool) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    legacy = {
        "text": "new",
        "vector": [0.5, 0.5],
        "completed": True,
        "reason": "selection: private; store: embedded stage",
        "refs" if legacy_refs else "superseded": [],
    }
    client.hset(f"{ROOT}:instruction-register:seat:registrations", "ref", json.dumps(legacy))
    result = RedisVectorStore(cast(HashClient, client)).registration("seat", "ref")
    assert result == Registration(
        Instruction("ref", "new"),
        (0.5, 0.5),
        (),
        completed=True,
        reason="selection: private; store: embedded stage",
        failed_stages=(),
    )
    client.close()


@pytest.mark.feature("instruction-register-engine")
@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_redis_store_rejects_non_finite_vectors_before_writing(value: float) -> None:
    import fakeredis

    client = fakeredis.FakeRedis()
    store = RedisVectorStore(cast(HashClient, client))

    with pytest.raises(ValueError, match="not JSON compliant"):
        store.put("seat", Instruction("ref", "text"), (value,))
    with pytest.raises(ValueError, match="not JSON compliant"):
        store.checkpoint("seat", Registration(Instruction("ref", "text"), (value,), ()))

    assert client.keys("*") == []
    client.close()


@pytest.mark.feature("instruction-register-engine")
def test_redis_keys_quote_every_namespace_character() -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    store = RedisVectorStore(cast(HashClient, client))

    store.put("team/seat:a", Instruction("ref", "text"), (1.0, 0.0))
    store.checkpoint("team/seat:a", Registration(Instruction("ref", "text"), (1.0, 0.0), ()))

    assert sorted(client.keys("*")) == [
        f"{ROOT}:instruction-register:team%2Fseat%3Aa",
        f"{ROOT}:instruction-register:team%2Fseat%3Aa:registrations",
    ]
    client.close()


@pytest.mark.feature("instruction-register-engine")
@pytest.mark.parametrize(
    "left,right,expected",
    [
        ((1.0, 2.0), (2.0, 4.0), 1.0),
        ((2.0, -3.0), (-2.0, 3.0), -1.0),
        ((3.0, 4.0), (4.0, -3.0), 0.0),
        ((0.0, 0.0), (1.0, 1.0), 0.0),
    ],
)
def test_cosine_scores_known_vectors(left: tuple[float, ...], right: tuple[float, ...], expected: float) -> None:
    assert vectors.cosine(left, right) == pytest.approx(expected)
