"""Tests for hooks.context.quota_policy — deterministic handoff / stop."""

import json
import time
from dataclasses import replace
from unittest.mock import patch

import pytest

from hooks import hook_manager
from hooks.context import quota_policy as qp
from scripts import session_bands
from scripts.routing.reservation import SlotGate
from scripts.routing.slots import account_key


def _c(account, week, sessions=0, cap=2):
    return qp.Candidate(account, week, sessions, time.time(), cap=cap)


def _decide(week, others, push=False):
    return qp.decide(
        account="alpha",
        week_used=week,
        week_reset=time.time() + 86400,
        others=others,
        push=push,
        week_pct=98,
        min_left=20,
    )


def test_a_session_with_only_a_week_window_still_reads_its_windows(monkeypatch):
    from hooks.context import quota_usage

    monkeypatch.delenv("AGENTIHOOKS_TARGET", raising=False)
    monkeypatch.setattr(quota_usage, "_load_native", lambda session: {"seven_day": {"used_percentage": 92.0}})
    assert qp._session_windows("s") == (92.0, None)
    monkeypatch.setattr(quota_usage, "_load_native", lambda session: {"five_hour": {"used_percentage": 92.0}})
    assert qp._session_windows("s") is None
    later = time.time() + 3600
    limits = {
        "five_hour": {"used_percentage": 40, "resets_at": later},
        "seven_day": {"used_percentage": 92.0, "resets_at": later},
    }
    monkeypatch.setattr(quota_usage, "_load_native", lambda session: limits)
    assert qp._session_windows("s") == (92.0, later)
    past = time.time() - 60
    limits = {"five_hour": {"used_percentage": 40}, "seven_day": {"used_percentage": 92.0, "resets_at": past}}
    assert qp._session_windows("s") == (0.0, past)


def test_other_accounts_read_a_week_only_account_and_refuse_a_rejected_or_weekless_one(monkeypatch):
    from scripts import claude_quota_balancer as balancer

    for account in ("open", "spent", "rejected", "weekless"):
        monkeypatch.setenv(f"AH_CC_TOKEN_{account}", f"available-{account}")
    week = balancer.QuotaWindow(30.0, None)
    missing = balancer.QuotaWindow()
    spent = balancer.QuotaWindow(90.0, int(time.time()) - 60)
    results = [
        balancer.ProbeResult("open", "allowed", "NORMAL", 70.0, missing, week),
        balancer.ProbeResult("spent", "allowed", "NORMAL", 70.0, spent, week),
        balancer.ProbeResult("rejected", "rejected", "BLOCKED", 0.0, missing, week),
        balancer.ProbeResult("weekless", "allowed", "UNKNOWN", None, spent, missing),
    ]
    observed = time.time()
    monkeypatch.setattr(balancer, "cached_observations", lambda: [(observed, result) for result in results])
    found = {candidate.account: (candidate.week_used, candidate.cap) for candidate in qp._other_accounts({})}
    assert found == {"open": (30.0, session_bands.OPEN), "spent": (30.0, session_bands.OPEN)}


def test_below_the_week_trigger_nothing_happens():
    assert _decide(97.9, []) is None


@pytest.mark.parametrize(
    ("week", "others", "action", "target"),
    [
        # Weekly limit: move to the best account with room.
        (98.5, [_c("beta", 40)], "handoff", "beta"),
        # Weekly limit, every other account nearly spent: the least-used one still wins.
        (98.5, [_c("beta", 90), _c("gamma", 93)], "handoff", "beta"),
        # Weekly limit, nothing else: stop.
        (98.5, [], "stop", None),
        # Accounts at their own trigger are never targets.
        (98.5, [_c("gamma", 98.1)], "stop", None),
        # This session's own account in the cache is ignored.
        (98.5, [_c("alpha", 0)], "stop", None),
    ],
)
def test_decision_matrix(week, others, action, target):
    d = _decide(week, others)

    assert d.action == action
    assert (d.target.account if d.target else None) == target


def test_accounts_below_the_session_cap_are_preferred():
    d = _decide(98.5, [_c("beta", 20, sessions=2), _c("gamma", 60, sessions=0)])

    assert d.target.account == "gamma"


def test_handoff_targets_are_judged_by_their_band_caps_alone():
    beta = qp.Candidate("beta", 20, 2, time.time(), cap=4)
    gamma = qp.Candidate("gamma", 60, 1, time.time(), cap=1)
    d = _decide(98.5, [beta, gamma])

    assert d.target.account == "beta"
    assert "2/4 sessions" in qp._others_text(d)
    assert "1/1 sessions" in qp._others_text(d)


def test_other_accounts_carry_their_band_cap(monkeypatch):
    for account in ("beta", "gamma", "delta", "eps"):
        monkeypatch.setenv(f"AH_CC_TOKEN_{account}", account)
    from scripts import claude_quota_balancer as balancer

    def result(account, five_used, week_used):
        return balancer.ProbeResult(
            account,
            "allowed",
            "NORMAL",
            70.0,
            balancer.QuotaWindow(five_used, None),
            balancer.QuotaWindow(week_used, None),
        )

    seen = [
        result("beta", 10.0, 30.0),
        result("gamma", 55.0, 30.0),
        result("delta", 10.0, 96.0),
        result("eps", 60.5, 30.0),
    ]
    monkeypatch.setattr(balancer, "cached_observations", lambda: [(time.time(), found) for found in seen])
    assert [(c.account, c.cap) for c in qp._other_accounts({"beta": 3})] == [
        ("beta", session_bands.OPEN),
        ("gamma", session_bands.OPEN),
        ("delta", 0),
        ("eps", session_bands.OPEN),
    ]


@pytest.mark.parametrize("cap", [0, 2, 3, 4, 6])
def test_only_the_band_cap_decides_whether_an_account_is_full(cap):
    assert qp.Candidate("beta", 30, cap, time.time(), cap=cap).full()
    assert qp.Candidate("beta", 30, cap + 1, time.time(), cap=cap).full()
    if cap:
        assert not qp.Candidate("beta", 30, cap - 1, time.time(), cap=cap).full()


def test_a_stale_target_has_no_session_cap_until_the_router_refreshes_it():
    stale = qp.Candidate("beta", 30, 100, time.time(), cap=None)
    assert not stale.full()
    d = _decide(98.5, [stale])
    assert d.target == stale


def test_other_accounts_count_an_account_with_no_live_session_as_zero(monkeypatch):
    monkeypatch.setenv("AH_CC_TOKEN_beta", "available")
    from scripts import claude_quota_balancer as balancer

    beta = balancer.ProbeResult(
        "beta", "allowed", "NORMAL", 70.0, balancer.QuotaWindow(10.0, None), balancer.QuotaWindow(30.0, None)
    )
    observed = time.time()
    monkeypatch.setattr(balancer, "cached_observations", lambda: [(observed, beta), (observed - 901, beta)])
    [found] = qp._other_accounts({})
    assert (found.sessions, found.observed_at) == (0, observed)


def test_a_stale_reading_stays_a_target_with_no_band_cap_for_the_router_to_refresh(monkeypatch):
    monkeypatch.setenv("AH_CC_TOKEN_beta", "available")
    from scripts import claude_quota_balancer as balancer

    beta = balancer.ProbeResult(
        "beta", "allowed", "NORMAL", 70.0, balancer.QuotaWindow(10.0, None), balancer.QuotaWindow(30.0, None)
    )
    observed = time.time() - 901
    monkeypatch.setattr(balancer, "cached_observations", lambda: [(observed, beta)])
    [found] = qp._other_accounts({})
    assert (found.account, found.observed_at, found.cap) == ("beta", observed, None)


def test_a_newer_fleet_observation_outranks_the_local_cache(monkeypatch):
    monkeypatch.setenv("AH_CC_TOKEN_beta", "available")
    from scripts import claude_quota_balancer as balancer

    def beta(week_used):
        return balancer.ProbeResult(
            "beta", "allowed", "NORMAL", 70.0, balancer.QuotaWindow(10.0, None), balancer.QuotaWindow(week_used, None)
        )

    observed = time.time()
    monkeypatch.setattr(balancer, "cached_observations", lambda: [(observed - 60, beta(0.0))])
    [found] = qp._other_accounts({}, [(observed, beta(100.0))])
    assert (found.week_used, found.observed_at) == (100.0, observed)
    [kept] = qp._other_accounts({}, [(observed - 120, beta(100.0))])
    assert kept.week_used == 0.0


def test_a_fleet_observation_wins_a_tie_with_the_local_cache(monkeypatch):
    monkeypatch.setenv("AH_CC_TOKEN_beta", "available")
    from scripts import claude_quota_balancer as balancer

    def beta(week_used):
        return balancer.ProbeResult(
            "beta", "allowed", "NORMAL", 70.0, balancer.QuotaWindow(10.0, None), balancer.QuotaWindow(week_used, None)
        )

    observed = time.time()
    monkeypatch.setattr(balancer, "cached_observations", lambda: [(observed, beta(0.0))])
    [found] = qp._other_accounts({}, [(observed, beta(100.0))])
    assert found.week_used == 100.0


def test_evaluate_reads_fleet_observations_from_its_environment(monkeypatch):
    seen = []
    monkeypatch.delenv("AH_ROUTE_API", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_FLEET_QUOTA", "1")
    monkeypatch.setattr(qp, "_session_windows", lambda session: (99, time.time() + 3600))
    monkeypatch.setattr("scripts.swarm_v2.quota.fleet_observations", lambda environ: seen.append(environ) or [])
    monkeypatch.setattr(qp, "_other_accounts", lambda sessions, fleet: [_c("beta", 30)] if fleet == [] else [])
    monkeypatch.setattr(qp, "_api_accounts", lambda sessions: [])
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: 1)
    monkeypatch.setattr("hooks.context.account_sessions.session_account", lambda pid: "alpha")
    monkeypatch.setattr("hooks.context.account_sessions.sessions_by_account", lambda: {})
    monkeypatch.setattr(qp, "push_active", lambda session: False)
    decision = qp.evaluate("subscription")
    assert (decision.action, decision.target.account) == ("handoff", "beta")
    assert seen[0]["AGENTIHOOKS_FLEET_QUOTA"] == "1"


def test_an_open_account_with_exactly_the_minimum_routing_left_wins_over_a_full_one():
    edge = qp.Candidate("beta", 100 - qp.MIN_ROUTING_LEFT, 0, time.time(), cap=6)
    full = qp.Candidate("gamma", 50, 5, time.time(), cap=4)
    assert _decide(98.5, [edge, full]).target.account == "beta"


def test_among_open_good_accounts_the_most_routing_left_wins():
    assert _decide(98.5, [_c("beta", 70), _c("gamma", 30)]).target.account == "gamma"


def test_a_stale_target_shows_an_unknown_cap_in_the_texts():
    stale = qp.Candidate("beta", 40, 1, time.time(), cap=None)
    d = _decide(98.5, [stale])
    assert qp._others_text(d) == "beta 60% left (7d 40% used, 1/unknown sessions)"
    assert "1/unknown sessions" in qp.render(d, "sess-1", "/tmp")


def test_a_week_without_a_reset_time_stops_with_an_unknown_reset() -> None:
    stop = replace(_decide(98.5, []), week_reset=None)
    assert "Resets unknown. No other account has room" in qp.render(stop, "sess-1", "/tmp")


def test_operator_push_replaces_stop():
    assert _decide(98.5, [], push=True).action == "push"
    assert _decide(98.5, [_c("beta", 40)], push=True).action == "handoff"


def test_push_signal_is_recorded_only_when_not_negated(tmp_path):
    with patch.object(qp, "AGENTIHOOKS_HOME", tmp_path):
        assert not qp.record_push_signal("s1", "don't keep pushing")
        assert not qp.push_active("s1")
        assert qp.record_push_signal("s1", "ok keep pushing until it dies")
        assert qp.push_active("s1")
        qp.clear_session_state("s1")
        assert not qp.push_active("s1")


def test_handoff_directive_names_the_command_and_the_document():
    d = _decide(98.5, [_c("beta", 40)])

    text = qp.render(d, "sess-1", "/home/u/dev/repo")

    assert text.startswith("QUOTA HANDOFF REQUIRED")
    assert "agentihooks init-agent --handoff" in text
    assert "sess-1.md" in text
    assert "beta has 60% left" in text


def test_a_swarm_session_hands_off_through_its_seat(monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    d = _decide(98.5, [_c("beta", 40)])

    text = qp.render(d, "sess-1", "/home/u/dev/repo")

    assert text.startswith("QUOTA HANDOFF REQUIRED")
    assert "Run: agentihooks swarm demo handoff DOC --reason quota\n" in text
    assert "init-agent" not in text
    assert "keeps your seat and task" in text


def test_stop_directive_asks_for_another_account():
    text = qp.render(_decide(98.5, []), "sess-1", "/tmp")

    assert text.startswith("QUOTA STOP")
    assert "at least 2 accounts" in text
    assert '"keep pushing"' in text


@pytest.mark.feature("master-quota-login-guidance")
@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("name", ["master@123456-0001", "engineer@123456-0002", ""])
def test_quota_exhaustion_text_uses_the_master_login_only_for_masters(
    monkeypatch: pytest.MonkeyPatch, harness: str, name: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", harness)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "quota-swarm")
    monkeypatch.setattr(qp.time, "time", lambda: 1_800_000_000.0)
    monkeypatch.setattr(qp, "reset_when", lambda reset: "later" if reset == 1_800_086_400.0 else "wrong reset")
    decision = qp.Decision("stop", "week", "alpha", 98.5, 1_800_086_400.0, None, ())
    head = "7-day quota 98.5% used (limit 98%) on alpha."
    others = "no other account is configured; handoffs need at least 2 accounts"
    master = name.startswith("master@")
    prefix = "AH_CX_TOKEN_" if harness == "codex" else "AH_CC_TOKEN_"
    advice = (
        "Stop working and ask through the inbox for a master login slot added with "
        "agentihooks claude login --master. Tools are not blocked."
        if master
        else f"Stop working and tell the operator to add another {prefix}<slug> account, or to say "
        '"keep pushing" to continue on this account until 100%. Tools are not blocked.'
    )
    expected = f"QUOTA STOP — {head} Resets later. No other account has room: {others}.\n{advice}"
    assert qp.render(decision, "sess-1", "/repo") == expected


def test_pretool_alerts_stop_without_blocking():
    d = _decide(98.5, [])
    with patch.object(qp, "evaluate", return_value=d), patch.object(qp, "handed_off_block", return_value=None):
        block, ctx = qp.pretool("sess-1", "Bash", "/tmp")

    assert block is None
    assert ctx.startswith("QUOTA STOP")
    assert "Tools are not blocked." in ctx


def test_pretool_injects_handoff_without_blocking():
    d = _decide(98.5, [_c("beta", 40)])
    with patch.object(qp, "evaluate", return_value=d), patch.object(qp, "handed_off_block", return_value=None):
        block, ctx = qp.pretool("sess-1", "Write", "/tmp")

    assert block is None
    assert ctx.startswith("QUOTA HANDOFF REQUIRED")


def test_handed_off_session_is_blocked():
    with patch(
        "hooks.context.broadcast.session_status", return_value={"status": "handed_off", "handed_off_to": "beta"}
    ):
        block, ctx = qp.pretool("sess-1", "Bash", "/tmp")

    assert "handed its task off to account beta" in block
    assert ctx is None


def test_spent_windows_reset_after_their_reset_time():
    assert qp._effective(99.0, time.time() - 1, time.time()) == 0.0
    assert qp._effective(99.0, time.time() + 60, time.time()) == 99.0


def test_evaluate_reads_the_session_snapshot_and_the_router_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("AH_CC_TOKEN_beta", "available")
    from hooks.context import quota_usage
    from scripts import claude_quota_balancer as balancer

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(quota_usage, "AGENTIHOOKS_HOME", tmp_path)
    now = time.time()
    quota_usage.record_rate_limits(
        "sess-1",
        {
            "five_hour": {"used_percentage": 40, "resets_at": now + 3600},
            "seven_day": {"used_percentage": 98.6, "resets_at": now + 86400},
        },
    )
    beta = balancer.ProbeResult(
        "beta",
        "allowed",
        "NORMAL",
        70.0,
        balancer.QuotaWindow(10.0, int(now + 3600)),
        balancer.QuotaWindow(30.0, int(now + 86400)),
    )
    balancer._write_cache(
        tmp_path / "claude-router-cache.json",
        {
            "version": 1,
            "modes": {
                "normal": {
                    "accounts": {"AH_CC_TOKEN_beta": {"observed_at": now, "result": balancer._result_data(beta)}}
                }
            },
        },
    )
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda start=None: 1)
    monkeypatch.setattr("hooks.context.account_sessions.session_account", lambda pid: "alpha")
    monkeypatch.setattr("hooks.context.account_sessions.sessions_by_account", lambda: {"alpha": 1, "beta": 1})

    d = qp.evaluate("sess-1")
    assert d.target.cap == session_bands.OPEN

    assert d.action == "handoff"
    assert d.trigger == "week"
    assert d.target.account == "beta"
    assert d.target.sessions == 1


@pytest.mark.parametrize("source", ["cache", "fleet"])
@pytest.mark.parametrize("credentials", ["missing", "empty", "environment", "operator"])
def test_handoff_ignores_cached_accounts_without_credentials(tmp_path, monkeypatch, source, credentials):
    from dataclasses import replace

    from hooks.context import account_sessions, quota_usage
    from scripts import claude_quota_balancer as balancer
    from scripts.swarm_v2 import quota

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.delenv("AH_ROUTE_API", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_TARGET", raising=False)
    for name in tuple(qp.os.environ):
        if name.startswith(balancer.TOKEN_PREFIX):
            monkeypatch.delenv(name)
    available = credentials in ("environment", "operator")
    if credentials == "environment":
        monkeypatch.setenv("AH_CC_TOKEN_beta", "available")
    elif credentials == "empty":
        monkeypatch.setenv("AH_CC_TOKEN_beta", "")
    elif credentials == "operator":
        monkeypatch.setattr("scripts.operator_env.block_tokens", lambda: {"AH_CC_TOKEN_beta": "available"})
    monkeypatch.setattr(quota_usage, "AGENTIHOOKS_HOME", tmp_path)
    now = time.time()
    quota_usage.record_rate_limits(
        "stale-target",
        {
            "five_hour": {"used_percentage": 40, "resets_at": now + 3600},
            "seven_day": {"used_percentage": 99, "resets_at": now + 86400},
        },
    )
    beta = balancer.ProbeResult(
        "beta", "allowed", "NORMAL", 70.0, balancer.QuotaWindow(10.0, None), balancer.QuotaWindow(30.0, None)
    )
    balancer._write_cache(
        tmp_path / "claude-router-cache.json",
        {
            "version": 1,
            "modes": {
                "normal": {
                    "accounts": {
                        "AH_CC_TOKEN_removed": {
                            "observed_at": now,
                            "result": balancer._result_data(replace(beta, account="removed")),
                        },
                        "AH_CC_TOKEN_beta": {"observed_at": now, "result": balancer._result_data(beta)},
                    }
                }
            },
        }
        if source == "cache"
        else {},
    )
    monkeypatch.setattr(
        quota,
        "fleet_observations",
        lambda environ: [(now, replace(beta, account="removed")), (now, beta)] if source == "fleet" else [],
    )
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "alpha")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **_: {"alpha": 1, "beta": 1})
    monkeypatch.setattr(qp, "_api_accounts", lambda sessions: [])
    monkeypatch.setattr(qp, "push_active", lambda session: False)

    decision = qp.evaluate("stale-target")
    assert decision.action == ("handoff" if available else "stop")
    assert (decision.target.account if decision.target else None) == ("beta" if available else None)


def test_pre_tool_use_lets_the_tool_run_under_the_stop_alert():
    from hooks import hook_manager

    d = _decide(98.5, [])
    with patch.object(qp, "evaluate", return_value=d), patch.object(qp, "handed_off_block", return_value=None):
        hook_manager.on_pre_tool_use(
            {"tool_name": "Read", "tool_input": {"file_path": "/tmp/x"}, "session_id": "sess-stop", "cwd": "/tmp"}
        )


def test_pre_tool_use_raises_the_handed_off_block(monkeypatch):
    from hooks import hook_manager

    monkeypatch.setattr("hooks.config.QUOTA_POLICY_ENABLED", True)
    reason = "BLOCKED: this session handed its task off to account beta at 09:00."
    with (
        patch.object(qp, "handed_off_block", return_value=reason),
        patch.object(qp, "evaluate") as evaluate,
    ):
        with pytest.raises(hook_manager.BlockAction, match="handed its task off to account beta"):
            hook_manager.on_pre_tool_use(
                {"tool_name": "Read", "tool_input": {"file_path": "/tmp/x"}, "session_id": "sess-moved", "cwd": "/tmp"}
            )
    evaluate.assert_not_called()


def test_reserve_account_is_the_last_handoff_target():
    others = [_c("big", 30), _c("small", 88), _c("tiny", 96)]

    def pick(reserve):
        return qp.decide(
            account="alpha",
            week_used=97.5,
            week_reset=None,
            others=others,
            push=False,
            week_pct=97,
            min_left=20,
            reserve=reserve,
        )

    assert pick(frozenset()).target.account == "big"
    assert pick(frozenset({"big"})).target.account == "small"
    assert (
        qp.decide(
            account="alpha",
            week_used=97.5,
            week_reset=None,
            others=[_c("big", 30), _c("tiny", 96)],
            push=False,
            week_pct=97,
            min_left=20,
            reserve=frozenset({"big"}),
        ).target.account
        == "big"
    )


def test_reserve_account_below_the_cap_takes_the_handoff_before_full_accounts():
    def pick(others):
        return qp.decide(
            account="alpha",
            week_used=97.5,
            week_reset=None,
            others=others,
            push=False,
            week_pct=97,
            min_left=20,
            reserve=frozenset({"spare"}),
        ).target.account

    assert pick([_c("big", 12, 8), _c("mid", 44, 7), _c("spare", 62, 0)]) == "spare"
    assert pick([_c("big", 12, 8), _c("mid", 44, 2, cap=3), _c("spare", 62, 0)]) == "mid"


@pytest.mark.parametrize("week", [50, 98.5, 100])
def test_api_account_has_no_subscription_quota_decision(week):
    assert (
        qp.decide(
            account="api",
            week_used=week,
            week_reset=time.time() + 86400,
            others=[],
            push=False,
        )
        is None
    )


@pytest.mark.parametrize("tool", ["Bash", "CronCreate"])
def test_api_route_bypasses_snapshot_and_subscription_policy(monkeypatch, tool):
    monkeypatch.setenv("AH_ROUTE_API", "1")
    monkeypatch.setattr(qp, "_session_windows", lambda session: pytest.fail("api read subscription windows"))
    assert qp.evaluate("api-session") is None
    assert qp.pretool("api-session", tool, "/repo") == (None, None)
    assert qp.prompt_context("api-session", "/repo") is None


@pytest.mark.parametrize(
    "sessions,cap,expected", [(0, 1, "handoff"), (1, 1, None), (0, 0, None), (100, None, "handoff")]
)
def test_api_slot_replaces_stop_only_with_room(sessions, cap, expected):
    api = qp.Candidate("api", None, sessions, time.time(), cap)
    baseline = _decide(98.5, [])
    decision = _decide(98.5, [api])
    assert decision.action == (expected or baseline.action)
    assert decision.trigger == baseline.trigger
    assert (decision.target.account if decision.target else None) == ("api" if expected else None)
    text = qp.render(decision, "session", "/repo")
    assert "--route api" in text if expected else "--route api" not in text
    if expected:
        import shlex

        from scripts.init_agent import _parser

        command = next(line.removeprefix("2. Run: ") for line in text.splitlines() if line.startswith("2. Run: "))
        parsed = _parser().parse_args(shlex.split(command)[2:])
        assert parsed.handoff
        assert parsed.claude_args == ["--", "--route", "api"]


def test_operator_push_replaces_an_available_api_slot():
    api = qp.Candidate("api", None, 0, time.time(), None)
    assert _decide(98.5, [api], push=True).action == "push"
    assert _decide(0, [api]) is None


def test_configured_handoff_threshold_excludes_exactly_spent_targets():
    decision = qp.decide(
        account="alpha",
        week_used=100,
        week_reset=None,
        others=[_c("beta", 80)],
        push=False,
        week_pct=80,
    )
    assert decision.action == "stop"


def test_subscription_handoff_command_preserves_the_launcher_arguments():
    import shlex

    from scripts.init_agent import _parser

    text = qp.render(_decide(98.5, [_c("beta", 0)]), "session", "/repo")
    command = next(line.removeprefix("2. Run: ") for line in text.splitlines() if line.startswith("2. Run: "))
    parsed = _parser().parse_args(shlex.split(command)[2:])
    assert parsed.handoff
    assert parsed.agent == ""
    assert parsed.claude_args == []


@pytest.mark.parametrize(
    ("pid", "session", "blocked"), [(4242, "thread", True), (4243, "thread", False), (4242, "", False)]
)
def test_a_process_that_handed_its_resumed_conversation_on_is_blocked(tmp_path, monkeypatch, pid, session, blocked):
    from hooks.lifecycle import handoff_close

    monkeypatch.setattr(handoff_close, "_home", lambda: tmp_path)
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: pid)
    monkeypatch.setattr("hooks.context.broadcast.session_status", lambda session_id: {"status": "alive"})
    handoff_close.handoff_record(4242, "thread").touch()
    handoff_close.handoff_record(4242, "").touch()
    expected = "BLOCKED: this session handed its task off to account ? at ?. Stop working here and tell the operator where the work continues."
    assert qp.handed_off_block(session) == (expected if blocked else None)


def test_a_prompt_to_a_handed_off_process_gets_its_block_instead_of_a_new_handoff(monkeypatch):
    def handoff(session_id):
        raise AssertionError("a handed off process must not evaluate a new handoff")

    monkeypatch.setattr(qp, "handed_off_block", lambda session_id: f"BLOCKED: {session_id} moved")
    monkeypatch.setattr(qp, "evaluate", handoff)
    assert qp.prompt_context("thread", "/repo") == "BLOCKED: thread moved"


@pytest.mark.parametrize("harness", [None, "claude", "codex"])
def test_api_slot_uses_its_harness_settings_namespace(tmp_path, monkeypatch, harness):
    from scripts.routing import claude_api, codex_api, place
    from scripts.routing.settings import FileSettings

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    if harness is None:
        monkeypatch.delenv("AGENTIHOOKS_TARGET", raising=False)
    else:
        monkeypatch.setenv("AGENTIHOOKS_TARGET", harness)
    monkeypatch.setattr(place, "_client", lambda env: None)
    monkeypatch.setattr(claude_api, "provider", lambda env: "test")
    monkeypatch.setattr(codex_api, "provider", lambda env: "test")
    monkeypatch.setattr("hooks.context.account_sessions.codex_sessions_by_account", lambda: {"api": 2})
    settings = FileSettings(tmp_path / "routing-settings.json")
    settings.set("claude-api-max-sessions", 3, "operator", time.time())
    settings.set("codex-api-max-sessions", 4, "operator", time.time())
    (candidate,) = qp._api_accounts({"api": 1})
    assert candidate.account == "api"
    assert candidate.sessions == (2 if harness == "codex" else 1)
    assert candidate.cap == (4 if harness == "codex" else 3)
    assert candidate.week_used is None


MAIN_GATE = SlotGate("claude", frozenset({"main"}))


def _decide_reserved(week_used, ceiling, others=()):
    return qp.decide_reserved(
        ceiling,
        account="main",
        week_used=week_used,
        week_reset=None,
        others=list(others),
        push=False,
    )


@pytest.mark.feature("worker-quota-handoff-at-master-reservation")
def test_worker_on_the_master_account_hands_off_at_the_ceiling():
    other = qp.Candidate("spare", 10.0, 0, 0.0, 6)
    assert _decide_reserved(69.9, 70.0, [other]) is None
    decision = _decide_reserved(70.0, 70.0, [other])
    assert (decision.action, decision.trigger, decision.target.account) == ("handoff", "week", "spare")
    assert decision.week_used == 70.0
    assert _decide_reserved(70.0, None, [other]) is None
    assert _decide_reserved(98.5, None, [other]).week_used == 98.5


@pytest.mark.feature("worker-quota-handoff-at-master-reservation")
def test_reserved_candidates_take_no_handoff() -> None:
    held = qp.reserved([qp.Candidate("main", 70.0, 0, 0.0, 6)], MAIN_GATE)
    assert held[0].reserved
    assert not qp.reserved([qp.Candidate("main", 29.9, 0, 0.0, 6)], MAIN_GATE)[0].reserved
    decision = qp.decide(
        account="tired",
        week_used=99.0,
        week_reset=None,
        others=held,
        push=False,
    )
    assert decision.action == "stop"


@pytest.mark.feature("worker-quota-handoff-at-master-reservation")
@pytest.mark.parametrize(
    ("account", "master", "master_seat", "ceiling"),
    [
        ("main", False, False, 30.0),
        ("a_b", False, False, 30.0),
        ("other", False, False, None),
        ("main", True, False, None),
        ("main", False, True, 98.0),
        ("other", False, True, 98.0),
    ],
)
def test_own_ceiling_reads_the_slot_gate(account: str, master: bool, master_seat: bool, ceiling: float | None) -> None:
    gate = SlotGate("claude", frozenset({"main", "a-b"}))
    assert qp._own_ceiling(gate, account, master, master_seat) == ceiling


@pytest.mark.feature("worker-quota-handoff-at-master-reservation")
@pytest.mark.parametrize(
    ("account", "week_used", "closed"),
    [("main", None, False), ("other", 99.0, False), ("a_b", 30.0, True), ("main", 30.0, True)],
)
def test_reserved_marks_only_slot_accounts_at_the_gate_line(
    account: str, week_used: float | None, closed: bool
) -> None:
    gate = SlotGate("claude", frozenset({"main", "a-b"}))
    candidate = qp.Candidate(account, week_used, 0, 0.0, 6)
    assert qp.reserved([candidate], gate) == [replace(candidate, reserved=closed)]


def test_a_ceiling_handoff_names_the_ceiling_as_its_limit():
    spare = qp.Candidate("spare", 10.0, 0, 0.0, 6)
    assert qp._trigger_text(_decide_reserved(70.0, 70.0, [spare])) == "7-day quota 70.0% used (limit 70%)"
    assert _decide_reserved(98.5, None, [spare]).week_limit == qp.QUOTA_HANDOFF_WEEK_PCT


def test_a_week_window_past_the_ceiling_stops_on_the_week():
    decision = qp.decide_reserved(
        70.0,
        account="main",
        week_used=75.0,
        week_reset=None,
        others=[],
        push=False,
    )
    assert (decision.action, decision.trigger, decision.week_used) == ("stop", "week", 75.0)


def _evaluate(
    monkeypatch: pytest.MonkeyPatch, week_used: float, agent: str = ""
) -> tuple[list[str], list[tuple[float | None, dict]]]:
    from hooks.context import account_sessions
    from scripts.routing import reservation
    from scripts.swarm_v2 import quota

    for name in ("AH_ROUTE_API", "AGENTIHOOKS_TARGET", "AGENTIHOOKS_AGENT_NAME"):
        monkeypatch.delenv(name, raising=False)
    if agent:
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", agent)
    monkeypatch.setattr(qp, "_session_windows", lambda session_id: (week_used, None))
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "main")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **_: {})
    monkeypatch.setattr(quota, "fleet_observations", lambda environ: {})
    main = qp.Candidate("main", 75.0, 0, 0.0, 6)
    monkeypatch.setattr(qp, "_other_accounts", lambda sessions, observed: [main])
    monkeypatch.setattr(qp, "_api_accounts", lambda sessions: [])
    monkeypatch.setattr(qp, "push_active", lambda session_id: False)
    reads: list[str] = []
    decided: list[tuple[float | None, dict]] = []
    monkeypatch.setattr(reservation, "slot_gate", lambda harness, environ: reads.append(harness) or MAIN_GATE)
    monkeypatch.setattr(qp, "decide_reserved", lambda ceiling, **inputs: decided.append((ceiling, inputs)))
    assert qp.evaluate("s") is None
    return reads, decided


@pytest.mark.feature("worker-quota-handoff-at-master-reservation")
def test_evaluate_reads_no_slot_gate_below_the_slot_line(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _evaluate(monkeypatch, 29.9) == ([], [])


@pytest.mark.feature("worker-quota-handoff-at-master-reservation")
def test_evaluate_hands_a_worker_off_at_the_slot_line(monkeypatch: pytest.MonkeyPatch) -> None:
    reads, decided = _evaluate(monkeypatch, 30.0)
    assert reads == ["claude"]
    [(ceiling, inputs)] = decided
    assert (ceiling, inputs["account"], inputs["week_used"]) == (30.0, "main", 30.0)
    assert [c.reserved for c in inputs["others"]] == [True]


@pytest.mark.feature("worker-quota-handoff-at-master-reservation")
def test_evaluate_leaves_a_master_on_its_account_at_the_slot_line(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _evaluate(monkeypatch, 70.0, agent="master@1")[1] == []


@pytest.mark.feature("worker-quota-handoff-at-master-reservation")
def test_an_interactive_session_on_a_slot_account_ignores_the_slot_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AH_ROUTE_INTERACTIVE_main", "1")
    assert _evaluate(monkeypatch, 70.0)[1] == []


def _master_at(
    monkeypatch: pytest.MonkeyPatch,
    week_used: float,
    logins: list[tuple[str, float]] | tuple[()] = (),
    push: bool = False,
    others: list["qp.Candidate"] | None = None,
) -> qp.Decision | None:
    from hooks.context import account_sessions
    from scripts.routing import reservation
    from scripts.swarm_v2 import quota

    for name in ("AH_ROUTE_API", "AGENTIHOOKS_TARGET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "master@1")
    monkeypatch.setenv("AH_ROUTE_INTERACTIVE_main", "1")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(qp, "_session_windows", lambda session_id: (week_used, None))
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "main")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **_: {})
    monkeypatch.setattr(quota, "fleet_observations", lambda environ: {})
    if others is None:
        others = [
            qp.Candidate("main", week_used, 1, 0.0, 6, login=True),
            qp.Candidate("token", 5.0, 0, 0.0, 6),
            *(qp.Candidate(name, week, 0, 0.0, 6, login=True) for name, week in logins),
        ]
    monkeypatch.setattr(qp, "_other_accounts", lambda sessions, observed: others)
    monkeypatch.setattr(qp, "_api_accounts", lambda sessions: [qp.Candidate("api", None, 0, 0.0, 4)])
    monkeypatch.setattr(qp, "push_active", lambda session_id: push and session_id == "s")
    monkeypatch.setattr(reservation, "slot_gate", lambda harness, environ: SlotGate(harness, frozenset()))
    return qp.evaluate("s")


def test_a_master_hands_off_at_98_percent_of_the_week_to_the_claude_ai_login_with_the_most_room(monkeypatch):
    assert qp.QUOTA_HANDOFF_WEEK_PCT == 98
    decision = _master_at(monkeypatch, 98.0, logins=[("second", 60.0), ("third", 20.0)])
    assert (decision.action, decision.trigger, decision.account, decision.target.account) == (
        "handoff",
        "week",
        "main",
        "third",
    )
    assert "agentihooks swarm sw handoff DOC --reason quota" in qp.render(decision, "s", "/repo")
    assert _master_at(monkeypatch, 97.9, logins=[("third", 20.0)]) is None


@pytest.mark.feature("master-floor-agrees-with-handoff-week-line")
@pytest.mark.parametrize("threshold", [99.0, 100.0])
def test_a_nonprimary_master_keeps_its_handoff_floor_above_the_configured_threshold(
    monkeypatch: pytest.MonkeyPatch, threshold: float
) -> None:
    from scripts.routing import reservation

    monkeypatch.setattr(qp, "QUOTA_HANDOFF_WEEK_PCT", threshold)
    monkeypatch.setattr(reservation, "primary_login_ceiling", lambda account, environ: None)
    decision = _master_at(monkeypatch, 98.0, logins=[("second", 20.0)])
    assert decision is not None
    assert (decision.action, decision.trigger, decision.target.account) == ("handoff", "week", "second")
    assert _master_at(monkeypatch, 97.9, logins=[("second", 20.0)]) is None


def test_a_master_on_the_reserved_account_at_2_percent_hands_off_to_an_open_account(monkeypatch):
    from scripts.routing import reservation

    assert reservation.MASTER_LEAVES == 98.0
    decision = _master_at(monkeypatch, 98.0)
    assert (decision.action, decision.trigger, decision.account, decision.target.account) == (
        "handoff",
        "week",
        "main",
        "token",
    )
    assert (decision.week_used, decision.week_limit) == (98.0, 98.0)
    assert "agentihooks swarm sw handoff DOC --reason quota" in qp.render(decision, "s", "/repo")
    assert _master_at(monkeypatch, 98.0, logins=[("second", 20.0)]).target.account == "second"
    assert _master_at(monkeypatch, 97.9) is None


@pytest.mark.feature("master-primary-login-reserve-2pct")
def test_a_master_on_the_primary_login_at_90_percent_used_gets_no_handoff(monkeypatch):
    assert _master_at(monkeypatch, 90.0) is None


@pytest.mark.feature("master-primary-login-reserve-2pct")
def test_a_master_on_the_spent_reserved_account_is_never_handed_to_the_api(monkeypatch: pytest.MonkeyPatch) -> None:
    only_main = [qp.Candidate("main", 98.0, 1, 0.0, 6, login=True)]
    decision = _master_at(monkeypatch, 98.0, others=only_main)
    assert (decision.action, decision.target) == ("stop", None)
    assert _master_at(monkeypatch, 98.0, others=only_main, push=True).action == "push"


def test_only_masters_are_limited_to_claude_ai_logins():
    token, login = qp.Candidate("token", 5.0, 0, 0.0, 6), qp.Candidate("second", 5.0, 0, 0.0, 6, login=True)
    assert qp.master_targets([token, login], {"AGENTIHOOKS_AGENT_NAME": "master@a1b2c3-0001"}) == [login]
    assert qp.master_targets([token, login], {"AGENTIHOOKS_AGENT_NAME": "engineer@a1b2c3-0001"}) == [token, login]
    assert qp.master_targets([token, login], {}) == [token, login]


def test_a_master_on_the_primary_login_hands_off_at_its_reserve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_MASTER_LOGIN_ORDER", "main")
    decision = _master_at(monkeypatch, 98.0)
    assert decision is not None and decision.target is not None
    assert (decision.action, decision.trigger, decision.account, decision.target.account) == (
        "handoff",
        "week",
        "main",
        "token",
    )
    assert (decision.week_used, decision.week_limit) == (98.0, 98.0)
    assert "agentihooks swarm sw handoff DOC --reason quota" in qp.render(decision, "s", "/repo")
    assert _master_at(monkeypatch, 97.9) is None


def test_the_primary_login_reserve_setting_changes_the_handoff_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_MASTER_LOGIN_ORDER", "main")
    monkeypatch.setenv("AGENTIHOOKS_PRIMARY_LOGIN_RESERVE_PCT", "35")
    assert _master_at(monkeypatch, 64.9) is None
    decision = _master_at(monkeypatch, 65.0)
    assert decision is not None
    assert (decision.action, decision.week_limit) == ("handoff", 65.0)


@pytest.mark.parametrize("master,target", [(False, "claude"), (True, "codex")])
def test_primary_reserve_handoff_applies_only_to_claude_masters(
    monkeypatch: pytest.MonkeyPatch, master: bool, target: str
) -> None:
    from scripts.routing import reservation

    monkeypatch.setenv("AGENTIHOOKS_MASTER_LOGIN_ORDER", "main")
    monkeypatch.setenv(reservation.PRIMARY_RESERVE_ENV, "5")
    assert _master_at(monkeypatch, 95.0) is not None
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    with (
        patch.object(qp, "_master", return_value=master),
        patch.object(reservation, "primary_login_ceiling", side_effect=AssertionError("unexpected primary reserve")),
    ):
        assert qp.evaluate("s") is None


@pytest.mark.parametrize("reserve,week_used,limit", [(20.0, 80.0, 80.0), (1.0, 98.0, 98.0)])
def test_primary_reserve_and_existing_master_ceiling_use_the_lower_limit(
    monkeypatch: pytest.MonkeyPatch, reserve: float, week_used: float, limit: float
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_MASTER_LOGIN_ORDER", "main")
    monkeypatch.setenv("AGENTIHOOKS_PRIMARY_LOGIN_RESERVE_PCT", str(reserve))
    decision = _master_at(monkeypatch, week_used)
    assert decision is not None
    assert (decision.action, decision.week_limit) == ("handoff", limit)


@pytest.mark.parametrize("five_used", [None, 100.0])
@pytest.mark.parametrize("week_used", [10.0, 98.0])
def test_codex_handoff_policy_uses_only_current_and_target_weeks(monkeypatch, five_used, week_used):
    from hooks.context import account_sessions
    from scripts import codex_quota, codex_router
    from scripts.claude_quota_balancer import QuotaWindow

    current = codex_quota.CodexQuota(100, "pro", QuotaWindow(five_used, 500), QuotaWindow(week_used, 600))
    target = codex_quota.CodexQuota(100, "pro", QuotaWindow(100.0, 500), QuotaWindow(27.0, 600))
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.delenv("AH_ROUTE_API", raising=False)
    monkeypatch.setattr(qp.time, "time", lambda: 100)
    monkeypatch.setattr(codex_quota, "session_quota", lambda environ, session: current)
    monkeypatch.setattr(codex_router.CodexAccountSource, "pool", lambda self, environ: [])
    monkeypatch.setattr(codex_router, "quotas", lambda pool, environ: {"target": target})
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "self")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **_: {})
    monkeypatch.setattr(account_sessions, "codex_sessions_by_account", lambda: {"target": 0})
    monkeypatch.setattr(
        "scripts.routing.reservation.slot_gate", lambda harness, environ: SlotGate(harness, frozenset())
    )
    monkeypatch.setattr(qp, "_api_accounts", lambda sessions: [])
    monkeypatch.setattr(qp, "push_active", lambda session: False)
    observed = qp.evaluate("s")
    if week_used == 10.0:
        assert observed is None
    else:
        assert (observed.action, observed.trigger) == ("handoff", "week")
        assert observed.target.account == "target"
        assert observed.target.routing_left == 73.0


SLOT_ACCOUNTS = ("home", "slot_two", "slot_three", "slot_four", "slot_five")


def _slot_gate(harness: str = "claude") -> SlotGate:
    return SlotGate(harness, frozenset(account_key(each) for each in SLOT_ACCOUNTS))


def _slot_evaluate(
    monkeypatch: pytest.MonkeyPatch, account: str, week_used: float, agent: str = ""
) -> list[tuple[float | None, dict]]:
    from hooks.context import account_sessions
    from scripts.routing import reservation
    from scripts.swarm_v2 import quota

    for name in ("AH_ROUTE_API", "AGENTIHOOKS_TARGET", "AGENTIHOOKS_AGENT_NAME"):
        monkeypatch.delenv(name, raising=False)
    if agent:
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", agent)
    monkeypatch.setattr(qp, "_session_windows", lambda session_id: (week_used, None))
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: account)
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **_: {})
    monkeypatch.setattr(quota, "fleet_observations", lambda environ: {})
    targets = [qp.Candidate("slot_two", 30.0, 0, 0.0, 6), qp.Candidate("spare", 30.0, 0, 0.0, 6)]
    monkeypatch.setattr(qp, "_other_accounts", lambda sessions, observed: targets)
    monkeypatch.setattr(qp, "_api_accounts", lambda sessions: [])
    monkeypatch.setattr(qp, "_login_accounts", lambda environ: [])
    monkeypatch.setattr(qp, "push_active", lambda session_id: False)
    monkeypatch.setattr(reservation, "slot_gate", lambda harness, environ: _slot_gate(harness))
    decided: list[tuple[float | None, dict]] = []
    monkeypatch.setattr(qp, "decide_reserved", lambda ceiling, **inputs: decided.append((ceiling, inputs)))
    assert qp.evaluate("s") is None
    return decided


@pytest.mark.feature("worker-quota-stop-at-slot-line")
@pytest.mark.parametrize("account", SLOT_ACCOUNTS)
def test_a_worker_on_any_slot_account_gets_the_quota_stop_at_70_percent_left(
    monkeypatch: pytest.MonkeyPatch, account: str
) -> None:
    [(ceiling, inputs)] = _slot_evaluate(monkeypatch, account, 30.0)
    assert (ceiling, inputs["account"], inputs["week_used"]) == (30.0, account, 30.0)
    assert [(c.account, c.reserved) for c in inputs["others"]] == [("slot_two", True), ("spare", False)]
    assert _slot_evaluate(monkeypatch, account, 29.0) == []


@pytest.mark.feature("worker-quota-stop-at-slot-line")
def test_a_worker_on_a_non_slot_account_keeps_the_plain_handoff_line(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _slot_evaluate(monkeypatch, "spare", 30.0) == []
    [(ceiling, inputs)] = _slot_evaluate(monkeypatch, "spare", qp.QUOTA_HANDOFF_WEEK_PCT)
    assert (ceiling, inputs["week_used"]) == (None, qp.QUOTA_HANDOFF_WEEK_PCT)


@pytest.mark.feature("worker-quota-stop-at-slot-line")
def test_the_slot_line_spares_masters_and_interactive_sessions() -> None:
    gate = _slot_gate()
    assert qp._own_ceiling(gate, "slot_three", master=False) == 30.0
    assert qp._own_ceiling(gate, "slot-three", master=False) == 30.0
    assert qp._own_ceiling(gate, "spare", master=False) is None
    assert qp._own_ceiling(gate, "slot_three", master=True) is None
    assert qp._own_ceiling(gate, "slot_three", master=True, master_seat=True) == 98.0


@pytest.mark.feature("worker-quota-stop-at-slot-line")
def test_the_slot_gate_closes_handoff_targets_at_70_percent_left() -> None:
    candidates = [
        qp.Candidate("home", 30.0, 0, 0.0, 6),
        qp.Candidate("slot_five", 29.0, 0, 0.0, 6),
        qp.Candidate("slot_four", None, 0, 0.0, 6),
        qp.Candidate("spare", 90.0, 0, 0.0, 6),
    ]
    assert [c.reserved for c in qp.reserved(candidates, _slot_gate())] == [True, False, False, False]


ORDERED = "quota-order"
STEP = "2. Run: agentihooks init-agent --handoff"
BETA = qp.Candidate("beta", 40.0, 0, 1_800_000_000.0, 2)
HANDOFF = qp.Decision("handoff", "week", "alpha", 98.5, None, BETA, (BETA,))
STOP = qp.Decision("stop", "week", "alpha", 98.5, None, None, ())


def _decides(monkeypatch: pytest.MonkeyPatch, decision: qp.Decision) -> None:
    monkeypatch.setattr(qp, "evaluate", lambda session: decision)


def _call(capsys: pytest.CaptureFixture[str], session: str = ORDERED, **fields: str) -> str:
    capsys.readouterr()
    hook_manager.on_pre_tool_use(
        {"session_id": session, "tool_name": "Unknown", "tool_input": {}, "cwd": "/repo", **fields}
    )
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"].get("additionalContext", "") if out.strip() else ""


class TestOrderWholeOnce:
    @pytest.fixture(autouse=True)
    def quiet(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from hooks import config
        from hooks.targets import emitter

        monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
        monkeypatch.setattr(emitter, "_forced", True)
        for flag in ("BRAIN_ENABLED", "BROADCAST_ENABLED", "ENFORCEMENT_INJECTION_ENABLED", "RETRY_BREAKER_ENABLED"):
            monkeypatch.setattr(config, flag, False)
        monkeypatch.setattr(config, "SECRETS_MODE", "off")
        monkeypatch.setattr(config, "QUOTA_USAGE_INJECTION_ENABLED", False)
        monkeypatch.setattr(hook_manager, "_request_trace_flush", lambda payload, reason: None)
        monkeypatch.setattr(qp, "handed_off_block", lambda session: None)
        _decides(monkeypatch, HANDOFF)

    @pytest.mark.feature("quota-order-whole-once")
    def test_the_order_is_whole_once_and_then_one_line(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert STEP in _call(capsys)
        for _ in range(3):
            again = _call(capsys)
            assert again.startswith("QUOTA HANDOFF REQUIRED") and STEP not in again
            assert len(again.splitlines()) == 1 and len(again) < 300

    @pytest.mark.feature("quota-order-whole-once")
    def test_moving_numbers_do_not_make_a_new_order(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert STEP in _call(capsys)
        later = replace(BETA, week_used=47.0, sessions=1, observed_at=time.time())
        _decides(monkeypatch, replace(HANDOFF, week_used=99.0, target=later, others=(later,)))
        again = _call(capsys)
        assert STEP not in again and "99.0% used" in again

    @pytest.mark.feature("quota-order-whole-once")
    def test_another_route_account_or_action_is_told_whole(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _call(capsys)
        _decides(monkeypatch, replace(HANDOFF, target=replace(BETA, account="gamma")))
        assert STEP not in _call(capsys)
        _decides(monkeypatch, replace(HANDOFF, target=replace(BETA, account="api")))
        assert "--route api" in _call(capsys)
        _decides(monkeypatch, replace(HANDOFF, account="delta"))
        assert STEP in _call(capsys)
        _decides(monkeypatch, STOP)
        assert "No other account has room" in _call(capsys)
        again = _call(capsys)
        assert again.startswith("QUOTA STOP") and "No other account has room" not in again

    @pytest.mark.feature("quota-order-whole-once")
    def test_a_compaction_brings_the_whole_order_back(self, capsys: pytest.CaptureFixture[str]) -> None:
        _call(capsys)
        assert STEP not in _call(capsys)
        hook_manager.on_pre_compact({"session_id": ORDERED})
        assert STEP in _call(capsys)

    @pytest.mark.feature("quota-order-whole-once")
    def test_a_sub_agent_does_not_use_up_the_order_of_its_parent(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert STEP in _call(capsys, agent_id="helper")
        assert STEP in _call(capsys)
        assert STEP not in _call(capsys)

    @pytest.mark.feature("quota-order-whole-once")
    @pytest.mark.parametrize("before", [True, False])
    def test_a_sub_agent_gets_the_whole_order_after_its_parent(
        self, capsys: pytest.CaptureFixture[str], before: bool
    ) -> None:
        assert STEP in _call(capsys)
        for _ in range(2):
            helper = (
                _call(capsys, agent_id="helper")
                if before
                else qp.posttool_context(ORDERED, "Unknown", "/repo", "helper") or ""
            )
            assert STEP in helper
        assert STEP not in _call(capsys)

    @pytest.mark.feature("quota-order-whole-once")
    def test_a_claim_never_counts_for_an_order_another_process_put_on_record_since(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = qp.pretool(ORDERED, "Unknown", "/repo")[1] or ""
        _decides(monkeypatch, STOP)
        assert "No other account has room" in (qp.pretool(ORDERED, "Unknown", "/repo")[1] or "")
        qp.claim_told(ORDERED, first)
        assert "No other account has room" in _call(capsys)

    @pytest.mark.feature("quota-order-whole-once")
    def test_an_order_the_budget_cut_is_told_whole_again(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fit = hook_manager._fit_pretool
        monkeypatch.setattr(hook_manager, "_fit_pretool", lambda blocks: fit(blocks)[:80])
        _call(capsys)
        monkeypatch.setattr(hook_manager, "_fit_pretool", fit)
        assert STEP in _call(capsys)

    @pytest.mark.feature("quota-order-whole-once")
    def test_a_session_without_an_id_always_gets_it_whole(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert STEP in _call(capsys, session="")
        assert STEP in _call(capsys, session="")

    @pytest.mark.feature("quota-order-whole-once")
    def test_a_prompt_and_a_tool_call_share_the_record(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[str] = []
        monkeypatch.setattr("hooks.common.inject_context", lambda text, **_options: seen.append(text))
        for _ in range(2):
            hook_manager._prompt_quota_policy({"cwd": "/repo"}, ORDERED, False)
        assert [STEP in text for text in seen] == [True, False]
        assert STEP not in _call(capsys)

    @pytest.mark.feature("quota-order-whole-once")
    def test_a_codex_session_gets_it_whole_once_after_a_tool(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[str] = []
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
        monkeypatch.setattr("hooks.common.inject_context", lambda text, **_options: seen.append(text))
        for name in ("_inject_inbox", "_inject_quota_refresh", "_inject_refocus"):
            monkeypatch.setattr(hook_manager, name, lambda *_a, **_k: None)
        for _ in range(2):
            hook_manager.on_pre_tool_use({"session_id": ORDERED, "tool_name": "Unknown", "tool_input": {}})
            hook_manager._inject_after_tool({"session_id": ORDERED, "tool_name": "Unknown", "cwd": "/repo"})
        orders = [text for text in seen if text.startswith("QUOTA HANDOFF REQUIRED")]
        assert [STEP in text for text in orders] == [True, False]
