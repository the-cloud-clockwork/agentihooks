"""The live check of the branch check wait answers no once a red selection holds it or a run of dev ends it."""

from typing import Any

import pytest

from scripts.feature_checks import selection_wait
from scripts.swarm import fresh_proof, run_wait

pytestmark = pytest.mark.unit

CHECK = "wait-ends-with-red-selection"


@pytest.mark.feature("run-wait-ends-with-red-selection")
def test_the_registered_check_sees_the_wait_end_with_its_selection() -> None:
    assert fresh_proof.CHECKS[CHECK] is selection_wait.ends_with_selection
    assert selection_wait.ends_with_selection()


@pytest.mark.feature("run-wait-ends-with-red-selection")
@pytest.mark.parametrize("answer", ["", "its test selection failed"])
def test_the_registered_check_fails_once_the_wait_holds_or_ends_whatever_the_selection_says(
    monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    def judged(_repo: str, _number: str, _caller: str, _run: dict[str, Any]) -> str:
        return answer and f"{answer}: {selection_wait.REASON}"

    monkeypatch.setattr(run_wait, "_red_selection", judged)
    assert not fresh_proof.CHECKS[CHECK]()
