import pytest

from hooks.context import operator_words
from scripts.feature_checks import launch_text_not_his_words
from scripts.swarm import fresh_proof


@pytest.mark.feature("operator-words-relaunched-session")
def test_the_registered_check_preserves_typed_words_across_a_relaunch() -> None:
    assert fresh_proof.CHECKS["launch-text-not-his-words"]() is True


@pytest.mark.feature("operator-words-relaunched-session")
def test_the_check_fails_when_a_recovery_launch_is_filed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operator_words, "_launch_opening", lambda *args: False)
    assert launch_text_not_his_words.excluded() is False


@pytest.mark.feature("operator-words-relaunched-session")
def test_the_check_fails_when_filing_reports_success_without_keeping_words(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operator_words, "record", lambda *args, **kwargs: True)
    assert launch_text_not_his_words.excluded() is False
