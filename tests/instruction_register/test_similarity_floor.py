"""A stored instruction whose own cosine to the new one is under the similarity floor reaches neither the reranker
nor the judge, so no mark can retire it; search keeps every candidate."""

from collections.abc import Sequence
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.instruction_register import cli, gateway, swarm, vectors
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemoryEmbedder, MemoryReranker, MemorySource, MemoryVectorStore
from scripts.instruction_register.model import Candidate, Instruction, Outcome

NEW = Instruction("new", "new")
SAME = (1.0, 0.0)
CLOSE = (4.0, 3.0)
DISTANT = (3.0, 4.0)
ENV = "AGENTIHOOKS_INSTRUCTION_REGISTER_SIMILARITY_FLOOR"


class EagerReranker:
    """Scores every candidate it is shown as fully relevant."""

    def rerank(self, text: str, candidates: Sequence[Candidate], k: int) -> tuple[Candidate, ...]:
        return tuple(Candidate(candidate.instruction, 1.0) for candidate in candidates[:k])


class EagerJudge:
    """Marks every candidate it is shown for replacement and keeps what it was shown."""

    def __init__(self) -> None:
        self.shown: list[tuple[Candidate, ...]] = []

    def judge(self, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        self.shown.append(tuple(candidates))
        return tuple(candidate.instruction.ref for candidate in candidates)


def _stored(vectors_by_ref: dict[str, tuple[float, float]]) -> tuple[MemorySource, MemoryVectorStore]:
    entries = [Instruction(ref, f"text of {ref}") for ref in vectors_by_ref]
    store = MemoryVectorStore()
    for entry in entries:
        store.put("seat", entry, vectors_by_ref[entry.ref])
    return MemorySource({"seat": entries}), store


@pytest.mark.feature("instruction-register-similarity-floor")
def test_a_judge_that_marks_every_candidate_retires_no_unrelated_note() -> None:
    unrelated = {f"unrelated-{number}": DISTANT for number in range(10)}
    source, store = _stored({"related": SAME, **unrelated})
    judge = EagerJudge()
    engine = Register(MemoryEmbedder({"new": SAME}), EagerReranker(), judge, store, source)

    result = engine.register("seat", "new", "new")

    assert result == Outcome(NEW, ("related",), stored=True)
    assert [entry.ref for entry in source.entries("seat")] == list(unrelated)
    assert judge.shown == [(Candidate(Instruction("related", "text of related"), 1.0),)]


@pytest.mark.feature("instruction-register-similarity-floor")
def test_unrelated_notes_alone_reach_neither_the_reranker_nor_the_judge() -> None:
    unrelated = {f"unrelated-{number}": DISTANT for number in range(10)}
    source, store = _stored(unrelated)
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
    source, store = _stored({"old": DISTANT})
    engine = Register(
        MemoryEmbedder({"new": SAME}), EagerReranker(), EagerJudge(), store, source, similarity_floor=floor
    )

    result = engine.register("seat", "new", "new")

    assert result == Outcome(NEW, removed, stored=True)
    assert [entry.ref for entry in source.entries("seat")] == ([] if removed else ["old"])


@pytest.mark.feature("instruction-register-similarity-floor")
def test_the_default_floor_retires_a_close_note_and_keeps_a_distant_one() -> None:
    source, store = _stored({"close": CLOSE, "distant": DISTANT})
    engine = Register(MemoryEmbedder({"new": SAME}), EagerReranker(), EagerJudge(), store, source)

    result = engine.register("seat", "new", "new")

    assert engine.similarity_floor == vectors.SIMILARITY_FLOOR
    assert 0.6 < vectors.SIMILARITY_FLOOR <= 0.8
    assert result == Outcome(NEW, ("close",), stored=True)
    assert [entry.ref for entry in source.entries("seat")] == ["distant"]


@pytest.mark.feature("instruction-register-similarity-floor")
def test_search_keeps_candidates_under_the_floor() -> None:
    source, store = _stored({"same": SAME, "distant": DISTANT})
    engine = Register(
        MemoryEmbedder({"new": SAME}), MemoryReranker(), EagerJudge(), store, source, similarity_floor=0.99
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
    source, store = _stored({"old": DISTANT})
    builder = cli if builder_name == "cli" else swarm
    monkeypatch.setenv(ENV, floor)
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", "configured")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setattr(builder, "GatewayEmbedder", lambda: MemoryEmbedder({"new": SAME}))
    monkeypatch.setattr(builder, "GatewayReranker", EagerReranker)
    monkeypatch.setattr(builder, "ChatJudge", EagerJudge)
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
    assert gateway.settings().similarity_floor == vectors.SIMILARITY_FLOOR
    plain = gateway.Settings("http://localhost", "", "embedding", 1, "rerank", "judge")
    assert plain.similarity_floor == vectors.SIMILARITY_FLOOR
    monkeypatch.setenv(ENV, "0.85")
    assert gateway.settings().similarity_floor == 0.85
    assert gateway.settings().relevance_floor == 0.5


@pytest.mark.feature("instruction-register-similarity-floor")
def test_the_judge_is_told_to_replace_only_the_same_specific_subject() -> None:
    prompt = gateway.JUDGE_PROMPT

    assert (
        '"replace" only when the candidate and the new instruction give guidance about the same specific subject '
        "and a reader could not follow both"
    ) in prompt
    assert 'A candidate about a different subject is always "keep", however new the instruction is.' in prompt
    assert "the newest instruction wins" not in prompt
    assert '"verdicts"' in prompt
