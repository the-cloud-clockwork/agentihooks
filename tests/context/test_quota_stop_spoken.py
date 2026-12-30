from unittest.mock import patch

import pytest

from hooks.context import quota_policy as qp


def _stop(week_used: float) -> qp.Decision:
    return qp.Decision("stop", "week", "main", week_used, None, None, (), 30.0)


def _orders(decision: qp.Decision) -> tuple[str | None, str | None, str | None]:
    with (
        patch.object(qp, "evaluate", return_value=decision),
        patch.object(qp, "handed_off_block", return_value=None),
        patch.object(qp, "early_warning", return_value=None),
    ):
        block, context = qp.pretool("sess-1", "Bash", "/repo")
        prompt = qp.prompt_context("sess-1", "/repo")
    return block, context, prompt


@pytest.mark.feature("quota-stop-spoken-from-95-percent")
@pytest.mark.parametrize("week_used", [30.0, 57.0, 84.0, 94.9])
def test_a_stop_below_95_percent_of_the_week_says_nothing_to_the_agent(week_used: float) -> None:
    assert _orders(_stop(week_used)) == (None, None, None)


@pytest.mark.feature("quota-stop-spoken-from-95-percent")
@pytest.mark.parametrize("week_used", [95.0, 98.5, 100.0])
def test_a_stop_from_95_percent_of_the_week_reaches_the_agent(week_used: float) -> None:
    block, context, prompt = _orders(_stop(week_used))

    assert block is None
    assert context is not None and context.startswith("QUOTA STOP")
    assert prompt is not None and prompt.startswith("QUOTA STOP")


@pytest.mark.feature("quota-stop-spoken-from-95-percent")
def test_a_handoff_below_95_percent_of_the_week_still_reaches_the_agent() -> None:
    spare = qp.Candidate("spare", 10.0, 0, 0.0, 6)
    decision = qp.decide_reserved(30.0, account="main", week_used=31.0, week_reset=None, others=[spare], push=False)
    assert decision is not None and decision.action == "handoff"

    block, context, prompt = _orders(decision)

    assert block is None
    assert context is not None and context.startswith("QUOTA HANDOFF REQUIRED")
    assert prompt is not None and prompt.startswith("QUOTA HANDOFF REQUIRED")
