from typing import Any

import pytest

from scripts import gate_attempt

pytestmark = pytest.mark.unit


def gate(attempt: int, conclusion: str | None, event: str = "workflow_dispatch") -> dict[str, Any]:
    return {"event": event, "run_attempt": attempt, "conclusion": conclusion}


@pytest.mark.feature("gate-readers-know-reservation")
@pytest.mark.parametrize(
    ("run", "counts", "answered", "starts", "follows"),
    [
        pytest.param(gate(1, "skipped"), False, False, False, False, id="skipped first attempt"),
        pytest.param(gate(1, "success"), True, True, False, False, id="gate that is its first attempt"),
        pytest.param(gate(2, "success"), True, True, True, True, id="gate started behind its place"),
        pytest.param(gate(3, "failure"), True, True, False, True, id="rerun of a gate"),
        pytest.param(gate(1, "cancelled"), True, False, False, False, id="cancelled first attempt"),
        pytest.param(gate(2, "cancelled"), True, False, True, True, id="cancelled gate"),
        pytest.param(gate(2, None), True, False, True, True, id="gate that still runs"),
        pytest.param(gate(2, "success", "pull_request"), True, True, False, False, id="rerun of a pull request"),
    ],
)
def test_the_attempt_of_a_gate_that_counts(
    run: dict[str, Any], counts: bool, answered: bool, starts: bool, follows: bool
) -> None:
    found = (
        gate_attempt.counts(run),
        gate_attempt.answered(run),
        gate_attempt.starts_gate(run),
        gate_attempt.follows_place(run),
    )
    assert found == (counts, answered, starts, follows)


@pytest.mark.feature("gate-readers-know-reservation")
@pytest.mark.parametrize(("conclusion", "counts"), [("skipped", False), ("failure", True)])
def test_a_listed_row_without_event_and_attempt_is_read_by_its_conclusion(conclusion: str, counts: bool) -> None:
    row = {"id": 7, "conclusion": conclusion}
    assert (gate_attempt.counts(row), gate_attempt.answered(row)) == (counts, counts)
