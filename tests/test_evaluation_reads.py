"""The two texts the evaluation system reads from agentihooks, read with the expressions of its harness.

The harness lives in the evaluations folder beside the repositories. LAUNCH_LINE is the expression of its agent
module's launch line reader; SERVER_FAILED are the two marks of its scorer for a tool failure that is the
server's and not the agent's, searched with case ignored.
"""

import json
import re

import pytest

from scripts import claude_quota_balancer as balancer

LAUNCH_LINE = re.compile(r"\[agenti\] account=(\S+)[^\n]*?7d_left=(\S+)")
SERVER_FAILED = (r"did not run: the code of the \S+ server changed", r"server restarts now")


def _probe(five_hour: float, week: float) -> str:
    windows = {
        "five_hour": {"utilization": five_hour, "resetsAt": 4600},
        "seven_day": {"utilization": week, "resetsAt": 91000},
    }
    events = [
        {"type": "system", "subtype": "init", "model": "claude-haiku-4-5-20251001"},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": windows}},
        {
            "type": "result",
            "usage": {"input_tokens": 10, "cache_creation_input_tokens": 990, "cache_read_input_tokens": 0},
            "modelUsage": {"claude-haiku-4-5-20251001": {"contextWindow": 200000}},
        },
    ]
    return "\n".join(json.dumps(event) for event in events)


def _routed(include_fable: bool) -> str:
    result = balancer.parse_probe("LOW", _probe(0.30, 0.75), 100)
    decision = balancer.RouteDecision(balancer.Credential("AH_CC_TOKEN_LOW", "low-secret"), result, "cached", 0, 4)
    return balancer.format_selection(decision, include_fable=include_fable)


@pytest.mark.feature("evaluation-reads-launch-line-and-restart-notice")
@pytest.mark.parametrize("include_fable", [False, True])
def test_the_launch_line_names_the_account_and_the_week_left_where_an_evaluation_reads_them(
    include_fable: bool,
) -> None:
    printed = "the harness starts\n" + _routed(include_fable) + "\nthe answer follows\n"

    assert LAUNCH_LINE.findall(printed) == [("LOW", "25%")]


@pytest.mark.feature("evaluation-reads-launch-line-and-restart-notice")
def test_the_week_left_of_the_launch_line_is_the_week_and_not_the_five_hours() -> None:
    fields = dict(field.split("=", 1) for field in _routed(False).split()[1:])

    assert (fields["5h_left"], fields["7d_left"]) == ("70%", "25%")


@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.feature("evaluation-reads-launch-line-and-restart-notice")
def test_the_restart_notice_carries_both_marks_an_evaluation_sets_an_answer_aside_on() -> None:
    from scripts.mcp_serving.restart import RESTARTING

    assert all(re.search(mark, RESTARTING, re.IGNORECASE) for mark in SERVER_FAILED)
