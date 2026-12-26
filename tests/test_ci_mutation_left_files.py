"""The fresh session check for the files a mutation run left fails on a start that forgets them."""

import pytest

from scripts import ci_gate_dispatch
from scripts.feature_checks import mutation_left_files


@pytest.mark.feature("mutation-run-beside-the-next-gate")
@pytest.mark.parametrize("answer", [True, False])
def test_the_check_fails_on_a_start_that_does_not_read_what_was_left(
    monkeypatch: pytest.MonkeyPatch, answer: bool
) -> None:
    assert mutation_left_files.taken_again() is True
    monkeypatch.setattr(ci_gate_dispatch, "graded_all", lambda repository, run: answer)
    assert mutation_left_files.taken_again() is False
