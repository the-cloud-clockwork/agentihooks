from unittest.mock import Mock

import pytest

from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemoryEmbedder, MemorySource, MemoryVectorStore
from scripts.instruction_register.model import Candidate, Instruction, Outcome


@pytest.mark.feature("instruction-register-relevance-floor")
@pytest.mark.parametrize(
    ("vector", "relevance", "removed"),
    [((1.0, 0.0), 0.1, ()), ((0.0, 1.0), 0.9, ("old",))],
    ids=["unrelated-overmarked", "related-removable"],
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
