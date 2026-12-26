"""The fresh session check that a quote stands for the operator only when he typed it outside a pasted block."""

import pytest

from hooks.context import operator_words
from scripts.feature_checks import quoted_words
from scripts.swarm import fresh_proof


@pytest.mark.feature("quote-skips-pasted-text")
def test_the_check_passes_on_the_code_a_session_runs() -> None:
    assert fresh_proof.CHECKS["quote-skips-pasted-text"]() is True


@pytest.mark.feature("quote-skips-pasted-text")
@pytest.mark.parametrize("said", [quoted_words.PASTED, ""])
def test_the_check_fails_on_a_reader_that_hands_back_a_paste_or_hears_nothing(
    monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    def read(*_: object, **__: object) -> str:
        return said

    monkeypatch.setattr(operator_words, "matching", read)
    assert quoted_words.typed_alone() is False
