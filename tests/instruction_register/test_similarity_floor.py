"""A stored instruction whose own cosine to the new one is under the similarity floor reaches neither the reranker
nor the judge, so no mark can retire it; search keeps every candidate."""

from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock

import pytest

from scripts.instruction_register import cli, gateway, model, swarm
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import EagerModels, MemoryEmbedder, MemoryReranker, stored
from scripts.instruction_register.model import Candidate, Floors, Instruction, Outcome

NEW = Instruction("new", "new")
SAME = (1.0, 0.0)
CLOSE = (4.0, 3.0)
DISTANT = (3.0, 4.0)
ENV = "AGENTIHOOKS_INSTRUCTION_REGISTER_SIMILARITY_FLOOR"


@pytest.mark.feature("instruction-register-similarity-floor")
def test_a_judge_that_marks_every_candidate_retires_no_unrelated_note() -> None:
    unrelated = {f"unrelated-{number}": DISTANT for number in range(10)}
    source, store = stored("seat", {"related": SAME, **unrelated})
    models = EagerModels()
    engine = Register(MemoryEmbedder({"new": SAME}), models, models, store, source)

    result = engine.register("seat", "new", "new")

    assert result == Outcome(NEW, ("related",), stored=True)
    assert [entry.ref for entry in source.entries("seat")] == list(unrelated)
    assert models.shown == [(Candidate(Instruction("related", "text of related"), 1.0),)]


@pytest.mark.feature("instruction-register-similarity-floor")
def test_unrelated_notes_alone_reach_neither_the_reranker_nor_the_judge() -> None:
    unrelated = {f"unrelated-{number}": DISTANT for number in range(10)}
    source, store = stored("seat", unrelated)
    reranker, judge = Mock(), Mock()
    engine = Register(MemoryEmbedder({"new": SAME}), reranker, judge, store, source)

    result = engine.register("seat", "new", "new")

    assert result == Outcome(NEW, (), stored=True)
    assert [entry.ref for entry in source.entries("seat")] == list(unrelated)
    reranker.rerank.assert_not_called()
    judge.judge.assert_not_called()


@pytest.mark.feature("instruction-register-similarity-floor")
@pytest.mark.parametrize(
    ("floor", "removed"),
    [(0.59, ("old",)), (0.6, ("old",)), (0.61, ())],
    ids=["under-the-cosine", "equal", "over-the-cosine"],
)
def test_configured_similarity_floor_bounds_what_a_mark_can_retire(floor: float, removed: tuple[str, ...]) -> None:
    source, store = stored("seat", {"old": DISTANT})
    models = EagerModels()
    engine = Register(MemoryEmbedder({"new": SAME}), models, models, store, source, floors=Floors(similarity=floor))

    result = engine.register("seat", "new", "new")

    assert result == Outcome(NEW, removed, stored=True)
    assert [entry.ref for entry in source.entries("seat")] == ([] if removed else ["old"])


@pytest.mark.feature("instruction-register-similarity-floor")
def test_the_default_floor_retires_a_close_note_and_keeps_a_distant_one() -> None:
    source, store = stored("seat", {"close": CLOSE, "distant": DISTANT})
    models = EagerModels()
    engine = Register(MemoryEmbedder({"new": SAME}), models, models, store, source)

    result = engine.register("seat", "new", "new")

    assert engine.similarity_floor == model.SIMILARITY_FLOOR
    assert result == Outcome(NEW, ("close",), stored=True)
    assert [entry.ref for entry in source.entries("seat")] == ["distant"]


@pytest.mark.feature("instruction-register-similarity-floor")
def test_a_pending_checkpoint_lists_only_the_guarded_mark_and_its_retry_retires_no_unrelated_note() -> None:
    source, store = stored("seat", {"related": SAME, "unrelated": DISTANT})
    failing = Mock(wraps=store)
    failing.delete.side_effect = [RuntimeError("redis down"), DEFAULT]
    models = EagerModels()
    engine = Register(MemoryEmbedder({"new": SAME}), models, models, failing, source)

    first = engine.register("seat", "new", "new")
    saved = store.registration("seat", "new")
    second = engine.register("seat", "new", "new")

    assert first == Outcome(NEW, ("related",), reason="vector related: redis down", failed_stages=("vector",))
    assert saved is not None
    assert (saved.completed, saved.superseded) == (False, (Instruction("related", "text of related"),))
    assert second == Outcome(NEW, ("related",), stored=True)
    assert [entry.ref for entry in source.entries("seat")] == ["unrelated"]
    assert len(models.shown) == 1


@pytest.mark.feature("instruction-register-similarity-floor")
def test_search_keeps_candidates_under_the_floor() -> None:
    source, store = stored("seat", {"same": SAME, "distant": DISTANT})
    engine = Register(
        MemoryEmbedder({"new": SAME}), MemoryReranker(), EagerModels(), store, source, floors=Floors(similarity=0.99)
    )

    found = engine.search("seat", "new")

    assert found == (
        Candidate(Instruction("same", "text of same"), 1.0),
        Candidate(Instruction("distant", "text of distant"), 0.6),
    )


@pytest.mark.feature("instruction-register-similarity-floor")
@pytest.mark.parametrize("builder_name", ["cli", "swarm"])
@pytest.mark.parametrize(("floor", "removed"), [("0.55", ("old",)), ("0.65", ())], ids=["eligible", "ineligible"])
def test_production_builders_apply_the_configured_similarity_floor(
    monkeypatch: pytest.MonkeyPatch, builder_name: str, floor: str, removed: tuple[str, ...]
) -> None:
    source, store = stored("seat", {"old": DISTANT})
    builder = cli if builder_name == "cli" else swarm
    monkeypatch.setenv(ENV, floor)
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", "configured")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setattr(builder, "GatewayEmbedder", lambda: MemoryEmbedder({"new": SAME}))
    monkeypatch.setattr(builder, "GatewayReranker", EagerModels)
    monkeypatch.setattr(builder, "ChatJudge", EagerModels)
    monkeypatch.setattr(builder, "RedisVectorStore", lambda client: store)
    monkeypatch.setattr(cli, "import_module", lambda name: SimpleNamespace(Redis=SimpleNamespace(from_url=Mock())))

    engine = cli.build(source) if builder_name == "cli" else swarm.build(object(), source)
    result = engine.register("seat", "new", "new")

    assert result == Outcome(NEW, removed, stored=True)
    assert [entry.ref for entry in source.entries("seat")] == ([] if removed else ["old"])


@pytest.mark.feature("instruction-register-similarity-floor")
@pytest.mark.parametrize("value", ["invalid", "", "nan", "inf", "-inf"])
def test_an_invalid_similarity_floor_is_refused(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(ENV, value)

    with pytest.raises(ValueError, match="^instruction similarity floor must be finite$"):
        gateway.settings()


@pytest.mark.feature("instruction-register-similarity-floor")
def test_the_similarity_floor_has_a_default_and_is_read_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.delenv("AGENTIHOOKS_INSTRUCTION_REGISTER_RELEVANCE_FLOOR", raising=False)
    assert gateway.settings().similarity_floor == model.SIMILARITY_FLOOR
    plain = gateway.Settings("http://localhost", "", "embedding", 1, "rerank", "judge")
    assert plain.floors == Floors(0.5, model.SIMILARITY_FLOOR)
    monkeypatch.setenv(ENV, "0.85")
    assert gateway.settings().floors == Floors(0.5, 0.85)
