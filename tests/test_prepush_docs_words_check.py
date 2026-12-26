import sys
from unittest.mock import patch

import pytest

from scripts import ci_prepush
from scripts.feature_checks import prepush_docs_words
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-docs-words")
def test_the_check_fails_once_the_step_is_gone_or_refuses_none_or_every_line() -> None:
    assert prepush_docs_words.refuses()
    with patch.object(ci_prepush, "_docs_words_step", return_value=[]):
        assert prepush_docs_words.verdict(prepush_docs_words.PLANTED) is None
        assert not prepush_docs_words.refuses()
    said = f"print({prepush_docs_words.REFUSED[1]!r}, end='')"
    for script in ("", f"{said}; raise SystemExit(1)"):
        step = [("public page words", [sys.executable, "-c", script])]
        with patch.object(ci_prepush, "_docs_words_step", return_value=step):
            assert not prepush_docs_words.refuses()


@pytest.mark.feature("prepush-docs-words")
@pytest.mark.parametrize("refused", [True, False])
def test_the_registered_docs_words_check_answers_with_the_refusal(refused: bool) -> None:
    with patch.object(prepush_docs_words, "refuses", return_value=refused):
        assert fresh_proof.CHECKS["prepush-docs-words"]() is refused
