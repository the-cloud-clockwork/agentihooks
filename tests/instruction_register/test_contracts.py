from dataclasses import FrozenInstanceError

import pytest

from scripts.instruction_register import Candidate, Instruction, Outcome, Register
from scripts.instruction_register.fakes import (
    MemoryEmbedder,
    MemoryJudge,
    MemoryReranker,
    MemorySource,
    MemoryVectorStore,
)
from scripts.instruction_register.ports import Embedder, Judge, Reranker, Source, VectorStore


@pytest.mark.feature("instruction-register-engine")
def test_memory_ports_satisfy_runtime_checkable_contracts() -> None:
    assert isinstance(MemoryEmbedder({}), Embedder)
    assert isinstance(MemoryReranker(), Reranker)
    assert isinstance(MemoryJudge(), Judge)
    assert isinstance(MemorySource({}), Source)
    assert isinstance(MemoryVectorStore(), VectorStore)
    assert not isinstance(object(), Embedder)
    assert not isinstance(object(), Reranker)
    assert not isinstance(object(), Judge)
    assert not isinstance(object(), Source)
    assert not isinstance(object(), VectorStore)


@pytest.mark.feature("instruction-register-engine")
def test_memory_source_removal_is_idempotent_for_unknown_namespaces_and_refs() -> None:
    source = MemorySource({"seat": [Instruction("ref", "text")]})

    assert source.remove("missing", Instruction("ref", "text"))
    assert source.remove("seat", Instruction("missing", "text"))
    assert source.remove("seat", Instruction("ref", "text"))
    assert source.remove("seat", Instruction("ref", "text"))

    assert source.entries("seat") == ()
    assert source.entries("missing") == ()


@pytest.mark.feature("instruction-register-engine")
def test_memory_source_keeps_an_entry_whose_text_changed() -> None:
    current = Instruction("note", "use port 9000, never 8765")
    source = MemorySource({"seat": [current, Instruction("other", "other text")]})

    assert source.remove("seat", Instruction("note", "use port 8765")) is False
    assert source.entries("seat") == (current, Instruction("other", "other text"))
    assert source.remove("seat", current) is True
    assert source.entries("seat") == (Instruction("other", "other text"),)


@pytest.mark.parametrize(
    "value, field",
    [
        (Instruction("ref", "text"), "ref"),
        (Candidate(Instruction("ref", "text"), 1.0), "score"),
        (Outcome(Instruction("ref", "text")), "stored"),
    ],
)
@pytest.mark.feature("instruction-register-engine")
def test_model_values_are_frozen(value: object, field: str) -> None:
    with pytest.raises(FrozenInstanceError):
        setattr(value, field, None)


@pytest.mark.feature("instruction-register-engine")
def test_fake_ports_run_a_complete_registration_search_and_reindex() -> None:
    source = MemorySource({"seat": [Instruction("old", "old"), Instruction("new", "new")]})
    store = MemoryVectorStore()
    engine = Register(
        MemoryEmbedder({"old": (0.0, 1.0), "new": (0.0, 1.0)}), MemoryReranker(), MemoryJudge(["old"]), store, source
    )

    assert all(result.stored for result in engine.reindex("seat"))
    assert engine.register("seat", "new", "new").removed == ("old",)
    assert source.entries("seat") == (Instruction("new", "new"),)
    assert engine.search("seat", "new") == (Candidate(Instruction("new", "new"), 1.0),)
    assert engine.reindex("empty") == ()
