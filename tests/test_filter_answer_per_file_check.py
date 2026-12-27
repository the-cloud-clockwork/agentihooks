"""The fresh session check that a kept filter answer holds only for the file it was judged for."""

from typing import Any

import pytest

from hooks.classifier import answer_cache
from scripts.feature_checks import filter_answer_per_file
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("filter-answer-per-file")
def test_the_check_passes_on_the_code_a_session_runs() -> None:
    assert fresh_proof.CHECKS["filter-answer-per-file"] is filter_answer_per_file.judged_per_file
    assert filter_answer_per_file.judged_per_file() is True


@pytest.mark.feature("filter-answer-per-file")
def test_the_check_fails_when_the_key_forgets_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    def by_text(intent: str, question: str, finding: str, *_: Any) -> str:
        return finding

    monkeypatch.setattr(answer_cache, "key", by_text)
    assert filter_answer_per_file.judged_per_file() is False


@pytest.mark.feature("filter-answer-per-file")
def test_the_check_fails_when_no_answer_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    def forgets(answers: dict[str, bool]) -> None:
        return None

    monkeypatch.setattr(answer_cache, "store", forgets)
    assert filter_answer_per_file.judged_per_file() is False
