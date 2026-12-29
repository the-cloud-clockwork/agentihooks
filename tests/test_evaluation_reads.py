"""The two texts the evaluation system reads from agentihooks, read with the expressions its harness uses."""

import json
import re

import pytest

from scripts import claude_quota_balancer as balancer
from scripts.mcp_serving.restart import RESTARTING

LAUNCH_LINE = re.compile(r"\[agenti\] account=(\S+) routing_left=(\S+)[^\n]*?7d_left=(\S+)")
SERVER_FAILED = (r"did not run: the code of the \S+ server changed", r"server restarts now")
ORDINARY_FAILURE = "unknown doctrine id rule/none; list them with agentihooks doctrine index"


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

    assert LAUNCH_LINE.findall(printed) == [("LOW", "25%", "25%")]


@pytest.mark.feature("evaluation-reads-launch-line-and-restart-notice")
def test_the_launch_line_keeps_the_week_apart_from_the_five_hours() -> None:
    assert "5h_left=70% 7d_left=25%" in _routed(False)


@pytest.mark.feature("evaluation-reads-launch-line-and-restart-notice")
def test_the_restart_notice_carries_both_marks_an_evaluation_sets_an_answer_aside_on() -> None:
    assert all(re.search(mark, RESTARTING, re.IGNORECASE) for mark in SERVER_FAILED)


@pytest.mark.feature("evaluation-reads-launch-line-and-restart-notice")
def test_an_ordinary_failure_of_a_tool_carries_none_of_those_marks() -> None:
    assert not any(re.search(mark, ORDINARY_FAILURE, re.IGNORECASE) for mark in SERVER_FAILED)
