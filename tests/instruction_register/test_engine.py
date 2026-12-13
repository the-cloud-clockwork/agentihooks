from collections.abc import Callable, Sequence
from typing import cast
from unittest.mock import Mock, call

import pytest

from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import (
    MemoryEmbedder,
    MemoryJudge,
    MemoryReranker,
    MemorySource,
    MemoryVectorStore,
)
from scripts.instruction_register.model import Candidate, Instruction, Outcome, Registration
from scripts.instruction_register.ports import VectorStore
from scripts.instruction_register.redis_store import HashClient, RedisVectorStore


@pytest.fixture
def ports() -> Mock:
    old = Instruction("old", "old instruction")
    other = Instruction("other", "unrelated instruction")
    source = MemorySource({"seat": [old, other]})
    store = MemoryVectorStore()
    store.put("seat", old, (1.0, 0.0))
    store.put("seat", other, (0.0, 1.0))
    ports = Mock()
    ports.attach_mock(Mock(wraps=MemoryEmbedder({"new instruction": (1.0, 0.0)})), "embedder")
    ports.attach_mock(Mock(wraps=MemoryReranker()), "reranker")
    ports.attach_mock(Mock(wraps=MemoryJudge(["old"])), "judge")
    ports.attach_mock(Mock(wraps=store), "store")
    ports.attach_mock(Mock(wraps=source), "source")
    ports.reset_mock()
    return ports


def register(ports: Mock) -> Register:
    return Register(ports.embedder, ports.reranker, ports.judge, ports.store, ports.source)


@pytest.mark.feature("instruction-register-engine")
def test_registration_removes_only_judged_refs_before_saving_new_vector(ports: Mock) -> None:
    result = register(ports).register("seat", "new instruction", "new")

    assert result == Outcome(Instruction("new", "new instruction"), ("old",), stored=True)
    assert ports.mock_calls[-4:-1] == [
        call.source.remove("seat", Instruction("old", "old instruction")),
        call.store.delete("seat", "old"),
        call.store.put("seat", Instruction("new", "new instruction"), (1.0, 0.0)),
    ]
    ports.source.entries.assert_not_called()
    assert ports.source.entries("seat") == (Instruction("other", "unrelated instruction"),)
    assert [item.instruction.ref for item in ports.store.nearest("seat", (1.0, 0.0), 10)] == ["new", "other"]
    assert ports.mock_calls[:2] == [call.store.registration("seat", "new"), call.embedder.embed("new instruction")]
    ports.store.nearest.assert_any_call("seat", (1.0, 0.0), 50)


@pytest.mark.parametrize("port", ["store.nearest", "reranker.rerank", "judge.judge"])
@pytest.mark.feature("instruction-register-engine")
def test_gateway_failure_keeps_old_instructions_and_saves_new_vector(ports: Mock, port: str) -> None:
    owner, method = port.split(".")
    getattr(getattr(ports, owner), method).side_effect = RuntimeError("gateway down")

    result = register(ports).register("seat", "new instruction", "new")

    assert result == Outcome(
        Instruction("new", "new instruction"),
        stored=True,
        reason="selection: gateway down",
        failed_stages=("selection",),
    )
    ports.source.remove.assert_not_called()
    ports.store.delete.assert_not_called()
    ports.store.put.assert_called_once_with("seat", Instruction("new", "new instruction"), (1.0, 0.0))


@pytest.mark.feature("instruction-register-engine")
def test_embed_failure_stores_no_vector_and_removes_nothing(ports: Mock) -> None:
    ports.embedder.embed.side_effect = RuntimeError("embed down")

    assert register(ports).register("seat", "new instruction", "new") == Outcome(
        Instruction("new", "new instruction"), reason="embed: embed down", failed_stages=("embed",)
    )
    assert ports.mock_calls == [call.store.registration("seat", "new"), call.embedder.embed("new instruction")]


@pytest.mark.feature("instruction-register-engine")
def test_no_judged_refs_preserves_existing_entries(ports: Mock) -> None:
    ports.judge.judge.return_value = []

    assert register(ports).register("seat", "new instruction", "new").removed == ()
    ports.source.remove.assert_not_called()
    ports.store.delete.assert_not_called()


@pytest.mark.feature("instruction-register-engine")
def test_partial_source_failure_reports_progress_and_retry_finishes(ports: Mock) -> None:
    ports.store.put("seat", Instruction("other", "unrelated instruction"), (1.0, 0.0))
    ports.reset_mock()
    ports.reranker.rerank.return_value = (
        Candidate(Instruction("old", "old instruction"), 1.0),
        Candidate(Instruction("other", "unrelated instruction"), 1.0),
    )
    ports.judge.judge.return_value = ["old", "other"]
    source = MemorySource(
        {"seat": [Instruction("old", "old instruction"), Instruction("other", "unrelated instruction")]}
    )
    ports.attach_mock(Mock(wraps=source), "source")

    def remove(namespace: str, judged: Instruction) -> bool:
        if judged.ref == "other":
            raise RuntimeError("source down")
        return source.remove(namespace, judged)

    ports.source.remove.side_effect = remove

    first = register(ports).register("seat", "new instruction", "new")

    assert first == Outcome(
        Instruction("new", "new instruction"),
        ("old",),
        ("other",),
        reason="source other: source down; removal unconfirmed",
        failed_stages=("source",),
    )
    ports.store.put.assert_not_called()
    ports.store.delete.assert_called_once_with("seat", "old")
    ports.source.remove.side_effect = None
    ports.judge.judge.side_effect = None
    ports.judge.judge.return_value = ["other"]

    second = register(ports).register("seat", "new instruction", "new")

    assert second == Outcome(Instruction("new", "new instruction"), ("old", "other"), stored=True)
    assert ports.source.entries("seat") == ()
    assert [item.instruction.ref for item in ports.store.nearest("seat", (1.0, 0.0), 10)] == ["new"]


@pytest.mark.feature("instruction-register-engine")
def test_vector_delete_failure_reports_source_removal_and_retries_idempotently(ports: Mock) -> None:
    ports.store.delete.side_effect = RuntimeError("redis down")

    first = register(ports).register("seat", "new instruction", "new")

    assert first == Outcome(
        Instruction("new", "new instruction"), ("old",), reason="vector old: redis down", failed_stages=("vector",)
    )
    ports.store.put.assert_not_called()
    ports.store.delete.side_effect = None

    second = register(ports).register("seat", "new instruction", "new")

    assert second == Outcome(Instruction("new", "new instruction"), ("old",), stored=True)
    assert ports.source.remove.call_count == 1


@pytest.mark.feature("instruction-register-engine")
def test_vector_delete_failure_keeps_later_refs_pending(ports: Mock) -> None:
    ports.store.put("seat", Instruction("other", "unrelated instruction"), (1.0, 0.0))
    ports.reranker.rerank.return_value = (
        Candidate(Instruction("old", "old instruction"), 1.0),
        Candidate(Instruction("other", "unrelated instruction"), 1.0),
    )
    ports.judge.judge.return_value = ["old", "other"]
    ports.store.delete.side_effect = RuntimeError("redis down")

    result = register(ports).register("seat", "new instruction", "new")

    assert result == Outcome(
        Instruction("new", "new instruction"),
        ("old",),
        ("other",),
        reason="vector old: redis down",
        failed_stages=("vector",),
    )
    ports.source.remove.assert_called_once_with("seat", Instruction("old", "old instruction"))


@pytest.mark.parametrize("selection_error", [False, True])
@pytest.mark.feature("instruction-register-engine")
def test_store_failure_is_observable_after_selection(ports: Mock, selection_error: bool) -> None:
    ports.store.put.side_effect = RuntimeError("write down")
    if selection_error:
        ports.judge.judge.side_effect = RuntimeError("judge down")

    result = register(ports).register("seat", "new instruction", "new")

    assert not result.stored
    assert result.instruction == Instruction("new", "new instruction")
    assert result.removed == (() if selection_error else ("old",))
    assert result.reason == ("selection: judge down; store: write down" if selection_error else "store: write down")


@pytest.mark.feature("instruction-register-engine")
def test_retry_of_completed_registration_does_not_supersede_itself(ports: Mock) -> None:
    engine = register(ports)
    assert engine.register("seat", "new instruction", "new").stored
    ports.reset_mock()

    assert register(ports).register("seat", "new instruction", "new").stored

    ports.reranker.rerank.assert_not_called()
    ports.judge.judge.assert_not_called()
    ports.source.remove.assert_not_called()
    ports.store.put.assert_not_called()


@pytest.mark.parametrize("port, judge_calls", [("store.nearest", 1), ("reranker.rerank", 1), ("judge.judge", 2)])
@pytest.mark.feature("instruction-register-engine")
def test_retry_after_a_selection_error_asks_the_judge_again(ports: Mock, port: str, judge_calls: int) -> None:
    owner, method = port.split(".")
    failing = getattr(getattr(ports, owner), method)
    failing.side_effect = RuntimeError("gateway down")
    first = register(ports).register("seat", "new instruction", "new")
    ports.store.checkpoint.assert_not_called()
    failing.side_effect = None

    retry = register(ports).register("seat", "new instruction", "new")

    assert first == Outcome(
        Instruction("new", "new instruction"),
        stored=True,
        reason="selection: gateway down",
        failed_stages=("selection",),
    )
    assert retry == Outcome(Instruction("new", "new instruction"), ("old",), stored=True)
    assert ports.judge.judge.call_count == judge_calls
    assert ports.source.entries("seat") == (Instruction("other", "unrelated instruction"),)
    assert [item.instruction.ref for item in ports.store.nearest("seat", (1.0, 0.0), 10)] == ["new", "other"]


@pytest.mark.parametrize("backend", ["memory", "redis"])
@pytest.mark.feature("instruction-register-engine")
def test_superseded_instruction_registered_again_stores_its_vector(backend: str) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    store: VectorStore = MemoryVectorStore() if backend == "memory" else RedisVectorStore(cast(HashClient, client))
    first = Instruction("a", "use port 8765")
    second = Instruction("b", "use port 9000")
    source = MemorySource({"seat": [first]})
    embeddings = {first.text: (1.0, 0.0), second.text: (1.0, 0.0)}
    engine = Register(MemoryEmbedder(embeddings), MemoryReranker(), MemoryJudge(["a"]), store, source)
    assert engine.register("seat", first.text, first.ref).stored
    source.instructions["seat"][second.ref] = second
    assert engine.register("seat", second.text, second.ref).removed == ("a",)
    source.instructions["seat"][first.ref] = first

    again = engine.register("seat", first.text, first.ref)

    assert again == Outcome(first, stored=True)
    assert {item.instruction for item in store.nearest("seat", (1.0, 0.0), 10)} == {first, second}
    client.close()


@pytest.mark.feature("instruction-register-engine")
def test_removal_keeps_an_entry_rewritten_after_the_judge_saw_it(ports: Mock) -> None:
    ports.store.put("seat", Instruction("other", "unrelated instruction"), (1.0, 0.0))
    source = MemorySource(
        {"seat": [Instruction("old", "old instruction"), Instruction("other", "unrelated instruction")]}
    )
    ports.attach_mock(Mock(wraps=source), "source")
    rewritten = Instruction("old", "rewritten instruction")

    def judge(text: str, candidates: Sequence[Candidate]) -> list[str]:
        source.instructions["seat"]["old"] = rewritten
        return ["old", "other"]

    ports.judge.judge.side_effect = judge

    result = register(ports).register("seat", "new instruction", "new")

    kept = Instruction("old", "old instruction")
    assert (result.removed, result.pending, result.stored, result.reason) == (("other",), (), True, "")
    assert getattr(result, "kept", None) == (kept,)
    vectors = {item.instruction.ref: item.instruction.text for item in ports.store.nearest("seat", (1.0, 0.0), 10)}
    assert vectors["old"] == kept.text
    assert ports.source.remove.call_args_list == [
        call("seat", Instruction("old", "old instruction")),
        call("seat", Instruction("other", "unrelated instruction")),
    ]
    ports.store.delete.assert_called_once_with("seat", "other")
    assert source.entries("seat") == (rewritten,)
    assert {item.instruction.ref for item in ports.store.nearest("seat", (1.0, 0.0), 10)} == {"new", "old"}


@pytest.mark.feature("instruction-register-engine")
def test_a_failed_removal_still_reports_the_refusal_before_it(ports: Mock) -> None:
    ports.store.put("seat", Instruction("other", "unrelated instruction"), (1.0, 0.0))
    ports.reranker.rerank.return_value = (
        Candidate(Instruction("old", "old instruction"), 1.0),
        Candidate(Instruction("other", "unrelated instruction"), 1.0),
    )
    old = Instruction("old", "old instruction")
    source = MemorySource({"seat": [old, Instruction("other", "unrelated instruction")]})
    ports.attach_mock(Mock(wraps=source), "source")

    def judge(text: str, candidates: Sequence[Candidate]) -> list[str]:
        source.instructions["seat"]["old"] = Instruction("old", "rewritten instruction")
        return ["old", "other"]

    def remove(namespace: str, instruction: Instruction) -> bool:
        if instruction.ref == "other":
            raise RuntimeError("source down")
        return source.remove(namespace, instruction)

    ports.judge.judge.side_effect = judge
    ports.source.remove.side_effect = remove

    result = register(ports).register("seat", "new instruction", "new")

    assert result == Outcome(
        Instruction("new", "new instruction"),
        pending=("other",),
        reason="source other: source down; removal unconfirmed",
        failed_stages=("source",),
        kept=(old,),
    )


@pytest.mark.parametrize("port", ["reranker", "judge"])
@pytest.mark.feature("instruction-register-engine")
def test_gateway_cannot_delete_refs_outside_the_candidates(ports: Mock, port: str) -> None:
    if port == "judge":
        ports.judge.judge.return_value = ["foreign"]
    else:
        ports.reranker.rerank.return_value = [Candidate(Instruction("foreign", "not a candidate"), 1.0)]

    result = register(ports).register("seat", "new instruction", "new")

    assert result.stored and "outside its candidates" in result.reason
    assert result.reason == f"selection: {port} returned refs outside its candidates"
    assert not result.removed
    ports.source.remove.assert_not_called()
    ports.store.delete.assert_not_called()


@pytest.mark.feature("instruction-register-engine")
def test_judge_gets_at_most_ten_reranked_candidates(ports: Mock) -> None:
    candidates = [Candidate(Instruction(str(index), str(index)), 1.0) for index in range(15)]
    ports.store.nearest.return_value = candidates
    ports.reranker.rerank.return_value = candidates[::-1]
    ports.judge.judge.return_value = ["14", "14"]

    result = register(ports).register("seat", "new instruction", "new")

    assert result.removed == ("14",)
    assert ports.judge.judge.call_args.args[1] == tuple(candidates[::-1][:10])
    assert ports.judge.judge.call_args.args[0] == "new instruction"
    ports.reranker.rerank.assert_called_once_with("new instruction", tuple(candidates), 10)


@pytest.mark.feature("instruction-register-engine")
def test_reregistered_ref_is_never_judged_against_its_own_vector(ports: Mock) -> None:
    ports.store.put("seat", Instruction("other", "unrelated instruction"), (1.0, 0.0))
    ports.store.put("seat", Instruction("new", "earlier text"), (1.0, 0.0))
    ports.judge.judge.return_value = ["new", "old"]

    result = register(ports).register("seat", "new instruction", "new")

    candidates = ports.judge.judge.call_args.args[1]
    assert [candidate.instruction.ref for candidate in candidates] == ["old", "other"]
    assert result == Outcome(
        Instruction("new", "new instruction"),
        stored=True,
        reason="selection: judge returned refs outside its candidates",
        failed_stages=("selection",),
    )
    ports.source.remove.assert_not_called()


@pytest.mark.feature("instruction-register-engine")
def test_empty_namespace_indexes_without_gateway_selection(ports: Mock) -> None:
    result = register(ports).register("empty", "new instruction", "new")

    assert result == Outcome(Instruction("new", "new instruction"), stored=True)
    ports.reranker.rerank.assert_not_called()
    ports.judge.judge.assert_not_called()
    ports.source.remove.assert_not_called()


@pytest.mark.feature("instruction-register-engine")
def test_search_uses_embedding_and_reranking_without_mutation(ports: Mock) -> None:
    result = register(ports).search("seat", "new instruction", 1)

    assert result == (Candidate(Instruction("old", "old instruction"), 1.0),)
    ports.reranker.rerank.assert_called_once_with(
        "new instruction",
        (
            Candidate(Instruction("old", "old instruction"), 1.0),
            Candidate(Instruction("other", "unrelated instruction"), 0.0),
        ),
        1,
    )
    ports.judge.judge.assert_not_called()
    ports.source.remove.assert_not_called()
    ports.store.put.assert_not_called()


@pytest.mark.feature("instruction-register-engine")
def test_search_defaults_to_ten_reranked_candidates(ports: Mock) -> None:
    candidates = [Candidate(Instruction(str(index), str(index)), 1.0) for index in range(12)]
    ports.store.nearest.return_value = candidates

    result = register(ports).search("seat", "new instruction")

    assert result == tuple(candidates[:10])
    ports.reranker.rerank.assert_called_once_with("new instruction", tuple(candidates), 10)


@pytest.mark.parametrize("k", [0, -1])
@pytest.mark.feature("instruction-register-engine")
def test_nonpositive_search_returns_no_candidates(ports: Mock, k: int) -> None:
    assert register(ports).search("seat", "new instruction", k) == ()
    assert ports.mock_calls == []


@pytest.mark.feature("instruction-register-engine")
def test_reindex_embeds_source_entries_and_reports_each_failure(ports: Mock) -> None:
    ports.embedder.embed.side_effect = [(0.5, 0.5), RuntimeError("embed down")]

    results = register(ports).reindex("seat")

    assert results == (
        Outcome(Instruction("old", "old instruction"), stored=True),
        Outcome(Instruction("other", "unrelated instruction"), reason="embed: embed down", failed_stages=("embed",)),
    )
    ports.store.put.assert_called_once_with("seat", Instruction("old", "old instruction"), (0.5, 0.5))
    assert ports.embedder.embed.call_args_list == [call("old instruction"), call("unrelated instruction")]
    ports.source.remove.assert_not_called()
    ports.judge.judge.assert_not_called()


@pytest.mark.feature("instruction-register-engine")
def test_completed_retry_does_not_select_an_eleventh_instruction() -> None:
    items = [Instruction(str(index), "old") for index in range(11)]
    source = MemorySource({"seat": items})
    store = MemoryVectorStore()
    for item in items:
        store.put("seat", item, (1.0, 0.0))
    engine = Register(
        MemoryEmbedder({"new": (1.0, 0.0)}), MemoryReranker(), MemoryJudge([item.ref for item in items]), store, source
    )

    first = engine.register("seat", "new", "new")
    remaining = source.entries("seat")
    second = engine.register("seat", "new", "new")

    assert len(first.removed) == 10
    assert len(remaining) == 1
    assert second.stored and second.removed == ()
    assert source.entries("seat") == remaining


@pytest.mark.feature("instruction-register-engine")
def test_source_error_after_deletion_reports_the_observed_removal(ports: Mock) -> None:
    source = MemorySource(
        {"seat": [Instruction("old", "old instruction"), Instruction("other", "unrelated instruction")]}
    )
    ports.attach_mock(Mock(wraps=source), "source")

    def remove(namespace: str, judged: Instruction) -> bool:
        source.remove(namespace, judged)
        raise RuntimeError("reply lost")

    ports.source.remove.side_effect = remove
    result = register(ports).register("seat", "new instruction", "new")

    assert result.removed == ()
    assert result.pending == ("old",)
    assert not result.stored
    assert result.reason == "source old: reply lost; removal unconfirmed"
    ports.store.put.assert_not_called()

    retry = register(ports).register("seat", "new instruction", "new")

    assert retry.stored
    assert retry.removed == ("old",)
    assert ports.source.remove.call_count == 1


@pytest.mark.feature("instruction-register-engine")
@pytest.mark.parametrize("stage", ["read", "selection", "completion"])
def test_checkpoint_failures_stop_safely_and_report_vector_success(ports: Mock, stage: str) -> None:
    if stage == "read":
        ports.store.registration.side_effect = RuntimeError("checkpoint down")
    elif stage == "selection":
        ports.store.checkpoint.side_effect = RuntimeError("checkpoint down")
    else:
        ports.store.checkpoint.side_effect = [None, RuntimeError("checkpoint down")]

    result = register(ports).register("seat", "new instruction", "new")

    assert result.reason == "checkpoint: checkpoint down"
    assert result.failed_stages == ("checkpoint",)
    assert result.instruction == Instruction("new", "new instruction")
    assert result.stored is (stage == "completion")
    if stage != "completion":
        ports.source.remove.assert_not_called()
        ports.store.delete.assert_not_called()
        ports.store.put.assert_not_called()


@pytest.mark.feature("instruction-register-engine")
def test_retry_waits_for_source_confirmation_without_changing_selection(ports: Mock) -> None:
    ports.source.remove.side_effect = RuntimeError("source down")
    assert not register(ports).register("seat", "new instruction", "new").stored
    ports.source.remove.side_effect = None
    ports.reset_mock()
    ports.source.entries.side_effect = RuntimeError("read down")

    result = register(ports).register("seat", "new instruction", "new")

    assert result == Outcome(
        Instruction("new", "new instruction"),
        pending=("old",),
        reason="source read: read down",
        failed_stages=("source",),
    )
    ports.source.remove.assert_not_called()
    ports.store.put.assert_not_called()
    ports.judge.judge.assert_not_called()


@pytest.mark.feature("instruction-register-engine")
def test_source_removal_answering_none_is_a_pending_source_failure(ports: Mock) -> None:
    ports.source.remove.return_value = None

    result = register(ports).register("seat", "new instruction", "new")

    assert result == Outcome(
        Instruction("new", "new instruction"),
        pending=("old",),
        reason="source old: removal answered None, not True or False; removal unconfirmed",
        failed_stages=("source",),
    )
    ports.store.delete.assert_not_called()
    ports.store.put.assert_not_called()
    saved = ports.store.registration("seat", "new")
    assert saved is not None and not saved.completed
    assert Instruction("old", "old instruction") in ports.source.entries("seat")


@pytest.mark.parametrize("stage", ["completed", "resumed"])
@pytest.mark.feature("instruction-register-engine")
def test_retry_reads_the_checkpoint_before_embedding_and_finishes_while_the_embedder_is_down(
    ports: Mock, stage: str
) -> None:
    if stage == "resumed":
        ports.source.remove.side_effect = RuntimeError("source down")
    register(ports).register("seat", "new instruction", "new")
    ports.source.remove.side_effect = None
    ports.embedder.embed.side_effect = RuntimeError("embed down")
    ports.reset_mock()

    result = register(ports).register("seat", "new instruction", "new")

    removed = ("old",) if stage == "resumed" else ()
    assert result == Outcome(Instruction("new", "new instruction"), removed, stored=True)
    ports.embedder.embed.assert_not_called()
    assert Instruction("old", "old instruction") not in ports.source.entries("seat")


@pytest.mark.parametrize("backend", ["memory", "redis"])
@pytest.mark.feature("instruction-register-engine")
def test_reindex_drops_vectors_whose_source_entry_is_gone(backend: str) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    store: VectorStore = MemoryVectorStore() if backend == "memory" else RedisVectorStore(cast(HashClient, client))
    current = Instruction("kept", "kept instruction")
    store.put("seat", Instruction("gone", "gone instruction"), (1.0, 0.0, 0.0))
    store.put("seat", current, (1.0, 0.0, 0.0))
    source = MemorySource({"seat": [current]})
    engine = Register(MemoryEmbedder({current.text: (1.0, 0.0)}), MemoryReranker(), MemoryJudge(), store, source)

    assert engine.reindex("seat") == (Outcome(current, stored=True),)

    assert [item.instruction for item in store.nearest("seat", (1.0, 0.0), 10)] == [current]
    client.close()


@pytest.mark.parametrize("backend", ["memory", "redis"])
@pytest.mark.feature("instruction-register-engine")
def test_restored_text_after_a_failed_update_stores_its_own_vector(
    backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    store: VectorStore = MemoryVectorStore() if backend == "memory" else RedisVectorStore(cast(HashClient, client))
    first = Instruction("rule", "use port 8765")
    update = Instruction("rule", "use port 9000")
    source = MemorySource({"seat": [first]})
    embeddings = {first.text: (1.0, 0.0), update.text: (0.0, 1.0)}
    engine = Register(MemoryEmbedder(embeddings), MemoryReranker(), MemoryJudge(), store, source)
    assert engine.register("seat", first.text, first.ref) == Outcome(first, stored=True)
    source.instructions["seat"][update.ref] = update

    def unavailable(namespace: str, vector: tuple[float, ...], k: int) -> tuple[Candidate, ...]:
        raise RuntimeError("search down")

    with monkeypatch.context() as down:
        down.setattr(store, "nearest", unavailable)
        failed = engine.register("seat", update.text, update.ref)
    assert failed == Outcome(update, stored=True, reason="selection: search down", failed_stages=("selection",))
    source.instructions["seat"][first.ref] = first

    restored = engine.register("seat", first.text, first.ref)

    assert restored == Outcome(first, stored=True)
    assert [item.instruction for item in store.nearest("seat", (1.0, 0.0), 10)] == [first]
    client.close()


class InterleavedSource(MemorySource):
    def __init__(self, entries: dict[str, list[Instruction]]) -> None:
        super().__init__(entries)
        self.writes: list[Callable[[], None]] = []

    def entries(self, namespace: str) -> tuple[Instruction, ...]:
        snapshot = super().entries(namespace)
        while self.writes:
            self.writes.pop()()
        return snapshot


@pytest.mark.parametrize("backend", ["memory", "redis"])
@pytest.mark.feature("instruction-register-engine")
def test_reindex_drops_a_checkpoint_whose_text_it_replaces(backend: str) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    store: VectorStore = MemoryVectorStore() if backend == "memory" else RedisVectorStore(cast(HashClient, client))
    first = Instruction("rule", "use port 8765")
    update = Instruction("rule", "use port 9000")
    steady = Instruction("steady", "keep the ledger shared")
    source = MemorySource({"seat": [first, steady]})
    embeddings = {first.text: (1.0, 0.0), update.text: (0.0, 1.0), steady.text: (0.6, 0.8)}
    engine = Register(MemoryEmbedder(embeddings), MemoryReranker(), MemoryJudge(), store, source)
    assert engine.register("seat", first.text, first.ref) == Outcome(first, stored=True)
    assert engine.register("seat", steady.text, steady.ref) == Outcome(steady, stored=True)
    source.instructions["seat"][update.ref] = update

    assert engine.reindex("seat") == (Outcome(update, stored=True), Outcome(steady, stored=True))

    assert store.registration("seat", update.ref) is None
    kept = store.registration("seat", steady.ref)
    assert kept is not None and kept.instruction == steady and kept.completed
    source.instructions["seat"][first.ref] = first
    assert engine.register("seat", first.text, first.ref) == Outcome(first, stored=True)
    indexed = {item.instruction.ref: item.instruction for item in store.nearest("seat", (1.0, 0.0), 10)}
    assert indexed == {first.ref: first, steady.ref: steady}
    client.close()


@pytest.mark.parametrize("failing", ["registration", "delete"])
@pytest.mark.feature("instruction-register-engine")
def test_reindex_reports_a_checkpoint_failure_and_keeps_the_old_vector(ports: Mock, failing: str) -> None:
    old = Instruction("old", "old instruction")
    ports.store.checkpoint("seat", Registration(Instruction("old", "earlier text"), (0.0, 1.0), (), completed=True))
    ports.reset_mock()
    getattr(ports.store, failing).side_effect = RuntimeError("checkpoint down")
    ports.embedder.embed.side_effect = [(0.5, 0.5), (0.5, 0.5)]

    results = register(ports).reindex("seat")

    assert results[0] == Outcome(old, reason="checkpoint: checkpoint down", failed_stages=("checkpoint",))
    nearest = ports.store.nearest("seat", (1.0, 0.0), 1)[0]
    assert nearest.instruction == old
    assert nearest.score == pytest.approx(1.0)


@pytest.mark.parametrize("backend", ["memory", "redis"])
@pytest.mark.feature("instruction-register-engine")
def test_reindex_keeps_an_instruction_registered_between_its_reads(backend: str) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    store: VectorStore = MemoryVectorStore() if backend == "memory" else RedisVectorStore(cast(HashClient, client))
    kept = Instruction("kept", "kept instruction")
    added = Instruction("added", "added instruction")
    source = InterleavedSource({"seat": [kept]})
    embedder = MemoryEmbedder({kept.text: (1.0, 0.0), added.text: (0.0, 1.0)})
    engine = Register(embedder, MemoryReranker(), MemoryJudge(), store, source)

    def concurrent_add() -> None:
        source.instructions["seat"][added.ref] = added
        writer = Register(embedder, MemoryReranker(), MemoryJudge(), store, source)
        assert writer.register("seat", added.text, added.ref) == Outcome(added, stored=True)

    source.writes.append(concurrent_add)

    assert engine.reindex("seat") == (Outcome(kept, stored=True),)

    assert sorted(store.references("seat")) == ["added", "kept"]
    saved = store.registration("seat", added.ref)
    assert saved is not None and saved.instruction == added and saved.completed
    client.close()


@pytest.mark.parametrize("backend", ["memory", "redis"])
@pytest.mark.feature("instruction-register-reindex-pending-vectors")
def test_reindex_keeps_a_completed_same_text_checkpoint_as_it_was(backend: str) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    store: VectorStore = MemoryVectorStore() if backend == "memory" else RedisVectorStore(cast(HashClient, client))
    rule = Instruction("rule", "use port 8765")
    completed = Registration(rule, (1.0, 0.0, 0.0), (Instruction("old", "use port 80"),), completed=True)
    store.checkpoint("seat", completed)
    source = MemorySource({"seat": [rule]})
    engine = Register(MemoryEmbedder({rule.text: (1.0, 0.0)}), MemoryReranker(), MemoryJudge(), store, source)

    assert engine.reindex("seat") == (Outcome(rule, stored=True),)

    assert store.registration("seat", rule.ref) == completed
    client.close()


@pytest.mark.parametrize("backend", ["memory", "redis"])
@pytest.mark.feature("instruction-register-reindex-pending-vectors")
def test_retry_after_a_dimension_change_reindex_stores_the_reindexed_vector(
    backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    store: VectorStore = MemoryVectorStore() if backend == "memory" else RedisVectorStore(cast(HashClient, client))
    old = Instruction("old", "use port 8765")
    new = Instruction("new", "use port 9000")
    source = MemorySource({"seat": [old]})
    three = MemoryEmbedder({old.text: (1.0, 0.0, 0.0), new.text: (1.0, 0.0, 0.0)})
    before = Register(three, MemoryReranker(), MemoryJudge([old.ref]), store, source)
    assert before.register("seat", old.text, old.ref) == Outcome(old, stored=True)
    source.instructions["seat"][new.ref] = new

    def unavailable(namespace: str, instruction: Instruction) -> bool:
        raise RuntimeError("source down")

    with monkeypatch.context() as down:
        down.setattr(source, "remove", unavailable)
        interrupted = before.register("seat", new.text, new.ref)
    assert interrupted.pending == (old.ref,)
    two = MemoryEmbedder({old.text: (0.6, 0.8), new.text: (1.0, 0.0)})
    after = Register(two, MemoryReranker(), MemoryJudge([old.ref]), store, source)

    assert after.reindex("seat") == (Outcome(old, stored=True), Outcome(new, stored=True))
    assert store.registration("seat", new.ref) == Registration(new, (1.0, 0.0), (old,))
    assert after.register("seat", new.text, new.ref) == Outcome(new, (old.ref,), stored=True)

    assert [candidate.instruction for candidate in after.search("seat", new.text)] == [new]
    assert store.registration("seat", new.ref) == Registration(new, (1.0, 0.0), (old,), completed=True)
    client.close()


@pytest.mark.feature("instruction-register-reindex-pending-vectors")
def test_a_checkpoint_rewrite_failure_at_reindex_reports_the_line_and_keeps_its_old_vector(ports: Mock) -> None:
    old = Instruction("old", "old instruction")
    other = Instruction("other", "unrelated instruction")
    pending = Registration(old, (1.0, 0.0), (other,))
    ports.store.checkpoint("seat", pending)
    ports.reset_mock()
    ports.store.checkpoint.side_effect = RuntimeError("checkpoint down")
    ports.embedder.embed.side_effect = [(0.0, 1.0), (0.6, 0.8)]

    results = register(ports).reindex("seat")

    assert results == (
        Outcome(old, reason="checkpoint: checkpoint down", failed_stages=("checkpoint",)),
        Outcome(other, stored=True),
    )
    assert ports.store.registration("seat", old.ref) == pending
    assert ports.store.nearest("seat", (1.0, 0.0), 1) == (Candidate(old, 1.0),)


@pytest.mark.feature("instruction-register-engine")
def test_a_failed_checkpoint_clear_after_a_selection_error_reports_the_instruction(ports: Mock) -> None:
    ports.store.checkpoint("seat", Registration(Instruction("new", "earlier text"), (0.0, 1.0), ()))
    ports.reset_mock()
    ports.judge.judge.side_effect = RuntimeError("judge down")
    ports.store.delete.side_effect = RuntimeError("checkpoint down")

    result = register(ports).register("seat", "new instruction", "new")

    assert result == Outcome(
        Instruction("new", "new instruction"), reason="checkpoint: checkpoint down", failed_stages=("checkpoint",)
    )
    ports.store.put.assert_not_called()


@pytest.mark.parametrize(("failing", "detail"), [("store", "write down"), ("checkpoint", "checkpoint down")])
@pytest.mark.feature("instruction-stage-boundaries")
def test_a_resumed_reason_stays_verbatim_ahead_of_a_later_stage_failure(ports: Mock, failing: str, detail: str) -> None:
    new = Instruction("new", "new instruction")
    ports.store.checkpoint("seat", Registration(new, (1.0, 0.0), (), reason="XL batch selection was partial"))
    ports.reset_mock()
    getattr(ports.store, "put" if failing == "store" else "checkpoint").side_effect = RuntimeError(detail)

    result = register(ports).register("seat", "new instruction", "new")

    assert result == Outcome(
        new,
        stored=failing == "checkpoint",
        reason=f"XL batch selection was partial; {failing}: {detail}",
        failed_stages=(failing,),
    )


@pytest.mark.feature("instruction-register-engine")
def test_a_vector_delete_failure_after_a_refusal_reports_the_kept_instruction(ports: Mock) -> None:
    ports.store.put("seat", Instruction("other", "unrelated instruction"), (1.0, 0.0))
    ports.reranker.rerank.return_value = (
        Candidate(Instruction("old", "old instruction"), 1.0),
        Candidate(Instruction("other", "unrelated instruction"), 1.0),
    )
    old = Instruction("old", "old instruction")
    ports.judge.judge.side_effect = lambda text, candidates: ["old", "other"]
    ports.source.remove.side_effect = [False, True]
    ports.store.delete.side_effect = RuntimeError("vector down")

    result = register(ports).register("seat", "new instruction", "new")

    assert result == Outcome(
        Instruction("new", "new instruction"),
        ("other",),
        reason="vector other: vector down",
        failed_stages=("vector",),
        kept=(old,),
    )
