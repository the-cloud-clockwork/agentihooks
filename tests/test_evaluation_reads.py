"""The three texts the evaluation system reads from agentihooks, read with the expressions of its harness.

The harness lives in the evaluations folder beside the repositories. Its launch reader takes the last line that
starts with [agenti]: LAUNCH_LINE reads a routed line's account and week, BARE_LINE the reason of a line that
says the router gave no account. SERVER_FAILED are the two marks of its scorer for a tool failure that is the
server's and not the agent's, searched with case ignored.
"""

import json
import re

import pytest

from scripts import claude_quota_balancer as balancer
from scripts.routing import bare

LAUNCH_LINE = re.compile(r"\[agenti\] account=(\S+)[^\n]*?7d_left=(\S+)")
BARE_LINE = re.compile(r"router unavailable \((.*?)\)(?:; launching|$)")
SERVER_FAILED = (r"did not run: the code of the \S+ server changed", r"server restarts now")
NO_LOGIN = "native Claude login is expired or missing; renew the native Claude login"


def _last_launcher_line(printed: str) -> str:
    return [line.strip() for line in printed.splitlines() if line.strip().startswith("[agenti] ")][-1]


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


@pytest.mark.feature("evaluation-reads-launch-line-and-restart-notice")
@pytest.mark.parametrize("why", [NO_LOGIN, "no account has room (5 closed)"])
def test_the_bare_fallback_line_gives_its_reason_where_an_evaluation_reads_it(why: str) -> None:
    printed = "$ agenti\n" + bare.fallback_line(why) + "\n Opus 5.6 with high effort\n"

    line = _last_launcher_line(printed)
    reason = BARE_LINE.search(line)

    assert "router unavailable" in line
    assert reason is not None and reason.group(1) == why


@pytest.mark.feature("evaluation-reads-launch-line-and-restart-notice")
def test_a_start_on_the_bare_login_never_reads_as_the_account_of_the_start_before() -> None:
    printed = _routed(False) + "\nthe session ends\n$ agenti\n" + bare.fallback_line(NO_LOGIN) + "\n"

    assert LAUNCH_LINE.search(_last_launcher_line(printed)) is None
    assert LAUNCH_LINE.findall(_last_launcher_line(_routed(False) + "\n")) == [("LOW", "25%")]


@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.feature("evaluation-reads-launch-line-and-restart-notice")
def test_the_restart_notice_carries_both_marks_an_evaluation_sets_an_answer_aside_on() -> None:
    from scripts.mcp_serving.restart import RESTARTING

    assert all(re.search(mark, RESTARTING, re.IGNORECASE) for mark in SERVER_FAILED)
