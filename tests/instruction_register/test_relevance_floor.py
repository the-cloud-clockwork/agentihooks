from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.instruction_register import cli, gateway, swarm
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemoryEmbedder, MemorySource, MemoryVectorStore
from scripts.instruction_register.model import Candidate, Floors, Instruction, Outcome


@pytest.mark.feature("instruction-register-relevance-floor")
@pytest.mark.parametrize(
    ("vector", "relevance", "removed"),
    [
        ((1.0, 0.0), 0.1, ()),
        ((0.8, 0.6), 0.9, ("old",)),
        ((1.0, 0.0), 0.49, ()),
        ((1.0, 0.0), 0.5, ("old",)),
        ((1.0, 0.0), 0.51, ("old",)),
    ],
    ids=["unrelated-overmarked", "related-removable", "default-below", "default-equal", "default-above"],
)
def test_register_requires_reranker_relevance_before_removal(
    vector: tuple[float, ...], relevance: float, removed: tuple[str, ...]
) -> None:
    old = Instruction("old", "Preserve the existing instruction")
    source = Mock(wraps=MemorySource({"seat": [old]}))
    store = Mock(wraps=MemoryVectorStore())
    store.put("seat", old, vector)
    store.reset_mock()
    reranker = Mock()
    reranker.rerank.return_value = (Candidate(old, relevance),)
    judge = Mock()
    judge.judge.return_value = ("old",)
    engine = Register(MemoryEmbedder({"new": (1.0, 0.0)}), reranker, judge, store, source)

    result = engine.register("seat", "new", "new")

    assert result == Outcome(Instruction("new", "new"), removed, stored=True)
    assert source.entries("seat") == (() if removed else (old,))
    store.put.assert_called_once_with("seat", Instruction("new", "new"), (1.0, 0.0))
    if not removed:
        source.remove.assert_not_called()
        store.delete.assert_not_called()


@pytest.mark.feature("instruction-register-relevance-floor")
@pytest.mark.parametrize(
    ("score", "removed"),
    [(0.69, ()), (0.7, ("old",)), (0.71, ("old",))],
    ids=["below", "equal", "above"],
)
def test_configured_floor_controls_register_outcome(score: float, removed: tuple[str, ...]) -> None:
    old = Instruction("old", "old")
    source = MemorySource({"seat": [old]})
    store = MemoryVectorStore()
    store.put("seat", old, (1.0, 0.0))
    reranker = Mock()
    reranker.rerank.return_value = (Candidate(old, score),)
    judge = Mock()
    judge.judge.return_value = ("old",)
    engine = Register(MemoryEmbedder({"new": (1.0, 0.0)}), reranker, judge, store, source, floors=Floors(relevance=0.7))

    result = engine.register("seat", "new", "new")

    assert result == Outcome(Instruction("new", "new"), removed, stored=True)
    assert source.entries("seat") == (() if removed else (old,))


@pytest.mark.feature("instruction-register-relevance-floor")
def test_only_eligible_candidates_reach_the_judge_and_search_keeps_all() -> None:
    low = Instruction("low", "independent")
    high = Instruction("high", "replaced")
    source = MemorySource({"seat": [low, high]})
    store = MemoryVectorStore()
    store.put("seat", low, (1.0, 0.0))
    store.put("seat", high, (0.8, 0.6))
    reranker = Mock()
    reranker.rerank.return_value = (Candidate(low, 0.1), Candidate(high, 0.9))
    judge = Mock()
    judge.judge.return_value = ("high",)
    engine = Register(MemoryEmbedder({"new": (1.0, 0.0)}), reranker, judge, store, source)

    assert engine.search("seat", "new") == (Candidate(low, 0.1), Candidate(high, 0.9))
    result = engine.register("seat", "new", "new")

    assert result == Outcome(Instruction("new", "new"), ("high",), stored=True)
    assert source.entries("seat") == (low,)
    judge.judge.assert_called_once_with("new", (Candidate(high, 0.9),))


@pytest.mark.feature("instruction-register-relevance-floor")
@pytest.mark.parametrize("builder_name", ["cli", "swarm"])
@pytest.mark.parametrize(("floor", "removed"), [("0.8", ("old",)), ("0.95", ())], ids=["eligible", "ineligible"])
def test_production_builders_apply_configured_floor(
    monkeypatch: pytest.MonkeyPatch, builder_name: str, floor: str, removed: tuple[str, ...]
) -> None:
    old = Instruction("old", "old")
    source = MemorySource({"seat": [old]})
    store = MemoryVectorStore()
    store.put("seat", old, (1.0, 0.0))
    reranker = Mock()
    reranker.rerank.return_value = (Candidate(old, 0.9),)
    judge = Mock()
    judge.judge.return_value = ("old",)
    builder = cli if builder_name == "cli" else swarm
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_RELEVANCE_FLOOR", floor)
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", "configured")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setattr(builder, "GatewayEmbedder", lambda: MemoryEmbedder({"new": (1.0, 0.0)}))
    monkeypatch.setattr(builder, "GatewayReranker", lambda: reranker)
    monkeypatch.setattr(builder, "ChatJudge", lambda: judge)
    monkeypatch.setattr(builder, "RedisVectorStore", lambda client: store)
    monkeypatch.setattr(cli, "import_module", lambda name: SimpleNamespace(Redis=SimpleNamespace(from_url=Mock())))

    engine = cli.build(source) if builder_name == "cli" else swarm.build(object(), source)
    result = engine.register("seat", "new", "new")

    assert result == Outcome(Instruction("new", "new"), removed, stored=True)
    assert source.entries("seat") == (() if removed else (old,))


@pytest.mark.feature("instruction-register-relevance-floor")
@pytest.mark.parametrize("value", ["invalid", "", "nan", "inf", "-inf"])
def test_invalid_floor_configuration_is_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_RELEVANCE_FLOOR", value)

    with pytest.raises(ValueError, match="^instruction relevance floor must be finite$"):
        gateway.settings()


@pytest.mark.feature("instruction-register-relevance-floor")
def test_floor_configuration_has_a_default_and_is_read_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_INSTRUCTION_REGISTER_RELEVANCE_FLOOR", raising=False)
    assert gateway.settings().relevance_floor == 0.5
    assert gateway.Settings("http://localhost", "", "embedding", 1, "rerank", "judge").relevance_floor == 0.5
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_RELEVANCE_FLOOR", "0.85")
    assert gateway.settings().relevance_floor == 0.85
