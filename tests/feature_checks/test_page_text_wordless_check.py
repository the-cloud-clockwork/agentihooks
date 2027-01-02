"""The fresh session check that the page text filter grades only text that holds a word."""

import pytest

from hooks.filters.finders import string_literals
from scripts.feature_checks import page_text_wordless
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("page-text-filter-wordless-literals")
def test_the_check_passes_on_the_code_a_session_runs() -> None:
    assert fresh_proof.CHECKS["page-text-wordless"] is page_text_wordless.only_words_graded
    assert page_text_wordless.only_words_graded() is True


@pytest.mark.feature("page-text-filter-wordless-literals")
@pytest.mark.parametrize("holds_word", [True, False])
def test_the_check_fails_when_every_literal_gets_one_answer(monkeypatch: pytest.MonkeyPatch, holds_word: bool) -> None:
    def same(text: str) -> bool:
        return holds_word

    monkeypatch.setattr(string_literals, "_holds_word", same)
    assert page_text_wordless.only_words_graded() is False
