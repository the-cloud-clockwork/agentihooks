import sys
from unittest.mock import patch

import pytest

from scripts import ci_prepush
from scripts.feature_checks import prepush_docs_words
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-docs-words")
def test_the_check_fails_once_the_step_is_gone_or_refuses_none_or_every_line() -> None:
    parts = (
        ("public page words", prepush_docs_words.REFUSED[1], prepush_docs_words.refuses_words),
        ("public page baseline", prepush_docs_words.STALE[1], prepush_docs_words.compares_numbers),
    )
    assert prepush_docs_words.refuses()
    with patch.object(ci_prepush, "_docs_words_step", return_value=[]):
        assert prepush_docs_words.verdict(prepush_docs_words.PLANTED) is None
        assert prepush_docs_words.lowered(2) is None
        assert not any(part() for _, _, part in parts)
    for step, lines, part in parts:
        for script in ("", f"print({lines!r}, end=''); raise SystemExit(1)"):
            planned = [(step, [sys.executable, "-c", script])]
            with patch.object(ci_prepush, "_docs_words_step", return_value=planned):
                assert not part()


@pytest.mark.feature("prepush-docs-words")
@pytest.mark.parametrize(("words", "numbers"), [(True, False), (False, True)])
def test_the_check_needs_the_refused_word_and_the_compared_number(words: bool, numbers: bool) -> None:
    with (
        patch.object(prepush_docs_words, "refuses_words", return_value=words),
        patch.object(prepush_docs_words, "compares_numbers", return_value=numbers),
    ):
        assert not prepush_docs_words.refuses()


@pytest.mark.feature("prepush-docs-words")
@pytest.mark.parametrize("refused", [True, False])
def test_the_registered_docs_words_check_answers_with_the_refusal(refused: bool) -> None:
    with patch.object(prepush_docs_words, "refuses", return_value=refused):
        assert fresh_proof.CHECKS["prepush-docs-words"]() is refused
