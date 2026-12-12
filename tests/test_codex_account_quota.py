import base64
import json
import os
import shutil
import subprocess
import time
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from hooks.classifier import fallbacks
from hooks.classifier.errors import BackendFailure
from hooks.context import account_sessions
from scripts import agents_quota, codex_quota, codex_router, session_bands
from scripts.claude_quota_balancer import QuotaWindow
from scripts.codex_quota import CodexQuota
from scripts.codex_router import CodexAccount

NOW = 1_800_000_000
DEPLETED = "workspace_owner_credits_depleted"
ALPHA = "11111111-1111-1111-1111-111111111111"
BETA = "22222222-2222-2222-2222-222222222222"


def _stamp(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z")


def _event(at: float, limits: dict) -> str:
    return json.dumps(
        {"timestamp": _stamp(at), "type": "event_msg", "payload": {"type": "token_count", "rate_limits": limits}}
    )


def _windows(five: float, week: float, five_reset: int, week_reset: int, limit_id: str = "codex") -> dict:
    return {
        "limit_id": limit_id,
        "primary": {"used_percent": five, "window_minutes": 300, "resets_at": five_reset},
        "secondary": {"used_percent": week, "window_minutes": 10080, "resets_at": week_reset},
        "plan_type": "pro",
    }


def _depleted(limit_id: str = "premium") -> dict:
    return {
        "limit_id": limit_id,
        "primary": None,
        "secondary": None,
        "credits": {"has_credits": False, "unlimited": False, "balance": None},
        "plan_type": None,
        "rate_limit_reached_type": DEPLETED,
    }


def _rollout(home, session_id: str, lines: list[str], mtime: float):
    path = home / ".codex" / "sessions" / "2026" / "10" / "11" / f"rollout-2026-10-11T00-00-00-{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    os.utime(path, (mtime, mtime))
    return path


def _proc(root, pid, comm, ppid, argv, env):
    d = root / str(pid)
    d.mkdir(parents=True)
    (d / "comm").write_text(comm + "\n")
    (d / "stat").write_text(f"{pid} ({comm}) S {ppid} 0 0\n")
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    (d / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in env.items()) + b"\0")


def _jwt(account_id: str) -> str:
    claims = {codex_router.OPENAI_AUTH_CLAIM: {"chatgpt_account_id": account_id}}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"e30.{body}.sig"


def test_a_reached_limit_event_is_a_blocked_reading_that_names_its_reason():
    quota = codex_quota.parse_event(_event(NOW, _depleted()))
    assert quota == CodexQuota(observed_at=NOW, plan_type="?", reached=DEPLETED)
    assert quota.state == "BLOCKED"
    assert quota.highest_used is None


def test_a_reached_limit_keeps_the_windows_it_carries():
    limits = {**_windows(100.0, 40.0, NOW + 60, NOW + 6000), "rate_limit_reached_type": "rate_limit_reached"}
    quota = codex_quota.parse_event(_event(NOW, limits))
    assert quota.reached == "rate_limit_reached"
    assert quota.five_hour == QuotaWindow(used=100.0, resets_at=NOW + 60)
    assert quota.seven_day == QuotaWindow(used=40.0, resets_at=NOW + 6000)
    assert quota.state == "BLOCKED"


def test_windows_are_read_only_from_the_default_codex_limit_family():
    other = codex_quota.parse_event(_event(NOW, _windows(10.0, 20.0, NOW + 60, NOW + 6000, "codex_other")))
    assert other is None
    unnamed = {key: value for key, value in _windows(10.0, 20.0, NOW + 60, NOW + 6000).items() if key != "limit_id"}
    quota = codex_quota.parse_event(_event(NOW, unnamed))
    assert (quota.five_hour.used, quota.seven_day.used, quota.reached) == (10.0, 20.0, "")
    assert quota.state == "NORMAL"


def test_a_fresh_blocked_reading_takes_no_session_and_a_stale_one_is_unknown():
    blocked = CodexQuota(observed_at=NOW, plan_type="?", reached=DEPLETED)
    assert codex_router.account_cap(blocked, NOW) == 0
    assert codex_router.account_cap(blocked, NOW + 6 * 3600 + 1) is None
    full = CodexQuota(NOW, "pro", seven_day=QuotaWindow(used=10.0, resets_at=NOW + 6000), reached=DEPLETED)
    assert codex_router.account_cap(full, NOW) == 0


def test_an_unregistered_session_log_feeds_the_default_login_only_without_token_accounts(tmp_path, monkeypatch):
    _rollout(tmp_path, ALPHA, [_event(NOW, _windows(10.0, 50.0, NOW + 60, NOW + 6000))], mtime=NOW)
    _rollout(tmp_path, BETA, [_event(NOW - 60, _windows(10.0, 20.0, NOW + 60, NOW + 6000))], mtime=NOW - 60)
    monkeypatch.setattr(codex_router, "_registry", lambda: {BETA: {"account": "default"}})
    default = CodexAccount("default")
    assert codex_router.quotas([default], {"HOME": str(tmp_path)})["default"].seven_day.used == 50.0
    env = {"HOME": str(tmp_path), "AH_CX_TOKEN_alpha": "at-alpha"}
    readings = codex_router.quotas([default, CodexAccount("alpha", "AH_CX_TOKEN_alpha")], env)
    assert readings["default"].seven_day.used == 20.0
    assert readings["alpha"] is None


def test_the_reading_age_is_in_whole_minutes_and_never_negative():
    accounts = [CodexAccount("default")]
    ahead = CodexQuota(NOW + 30, "pro", seven_day=QuotaWindow(10.0, NOW + 6000))
    behind = CodexQuota(NOW - 119, "pro", seven_day=QuotaWindow(10.0, NOW + 6000))
    assert agents_quota.codex_rows(accounts, {"default": ahead}, {}, NOW + 0.5)[0].source == "session-log 0m ago"
    assert agents_quota.codex_rows(accounts, {"default": behind}, {}, NOW + 0.5)[0].source == "session-log 1m ago"


def test_the_newest_depleted_event_replaces_an_older_windowed_reading(tmp_path):
    lines = [_event(NOW - 600, _windows(98.0, 15.0, NOW + 60, NOW + 6000)), _event(NOW, _depleted())]
    _rollout(tmp_path, ALPHA, lines, mtime=NOW)
    quota = codex_quota.latest_codex_quota({"HOME": str(tmp_path)})
    assert (quota.observed_at, quota.reached, quota.five_hour.used) == (NOW, DEPLETED, None)


def test_a_routed_launch_counts_by_its_subcommand_after_the_router_options(tmp_path):
    root = tmp_path / "proc"
    alpha = {"AH_CX_TOKEN_alpha": "a", "CODEX_ACCESS_TOKEN": "a"}
    bearer = ["-c", 'model_provider="agentihooks-chatgpt"', "--config", "x=1"]
    _proc(root, 400, "codex", 1, ["codex", "--no-daemon", *bearer], alpha)
    _proc(root, 401, "codex", 1, ["codex", "--no-daemon", *bearer, "exec", "--json", "ok"], alpha)
    _proc(root, 402, "codex", 1, ["codex", "--no-daemon", "-c", "a=1", "app-server"], alpha)
    _proc(root, 403, "codex", 1, ["codex", "--no-daemon", "-c", "a=1", "mcp-server"], alpha)
    _proc(root, 404, "codex", 1, ["codex", "--no-daemon", "-c"], alpha)
    _proc(root, 405, "codex", 1, ["codex", "-c=exec", "resume"], {})
    _proc(root, 406, "codex", 1, ["codex", "--no-daemon", "exec", "x"], alpha)
    _proc(root, 407, "codex", 1, ["codex", "resume", "exec"], {})
    _proc(root, 408, "codex", 1, ["codex", "--config=x=1", "exec"], {})
    assert account_sessions.codex_sessions_by_account(root) == {"alpha": 4, "default": 3}
    assert account_sessions.live_codex_sessions(root) == 7


@pytest.mark.parametrize(
    "flag",
    [
        "-c",
        "--config",
        "--enable",
        "--disable",
        "--remote",
        "--remote-auth-token-env",
        "-i",
        "--image",
        "-m",
        "--model",
        "--local-provider",
        "-p",
        "--profile",
        "-s",
        "--sandbox",
        "-C",
        "--cd",
        "--add-dir",
        "-a",
        "--ask-for-approval",
    ],
)
def test_an_option_value_ahead_of_a_server_is_not_taken_for_the_subcommand(flag, tmp_path):
    root = tmp_path / "proc"
    _proc(root, 420, "codex", 1, ["codex", flag, "value", "mcp-server"], {"AH_CX_TOKEN_alpha": "a"})
    assert account_sessions.codex_sessions_by_account(root) == {}


def test_rows_say_stale_unknown_and_blocked_and_never_carry_a_stale_cap():
    accounts = [CodexAccount("default"), CodexAccount("alpha", "AH_CX_TOKEN_alpha"), CodexAccount("beta", "x")]
    stale = CodexQuota(NOW - 6 * 3600 - 1, "pro", QuotaWindow(10.0, NOW + 60), QuotaWindow(20.0, NOW + 6000))
    blocked = CodexQuota(NOW - 120.5, "?", reached=DEPLETED)
    rows = agents_quota.codex_rows(accounts, {"default": stale, "alpha": blocked}, {"alpha": 1}, NOW)
    assert [(row.account, row.state, row.cap, row.sessions) for row in rows] == [
        ("default", "STALE", None, 0),
        ("alpha", "CLOSED", 0, 1),
        ("beta", "UNKNOWN", None, 0),
    ]
    assert [(row.five_hour_left, row.seven_day_left) for row in rows] == [(None, 80.0), (None, None), (None, None)]
    assert rows[0].source == "session-log 6h00m ago"
    assert rows[1].source == f"session-log 2m ago, {DEPLETED}"
    assert rows[2].source == "no session log"


def test_a_fresh_reading_at_eight_percent_of_its_week_drains_like_capacity():
    drained = CodexQuota(NOW - 60, "pro", QuotaWindow(10.0, NOW + 60), QuotaWindow(92.0, NOW + 6000))
    [row] = agents_quota.codex_rows([CodexAccount("alpha", "AH_CX_TOKEN_alpha")], {"alpha": drained}, {}, NOW)
    assert (row.state, row.routing_left) == ("DRAIN", 8.0)
    assert row.cap


def test_an_old_reading_keeps_its_week_state_and_cap_without_its_old_five_hour_window(monkeypatch):
    monkeypatch.delenv("AGENTIHOOKS_CODEX_READING_MAX_AGE_H", raising=False)
    hot = CodexQuota(NOW - 3600, "pro", QuotaWindow(95.0, NOW + 60), QuotaWindow(20.0, NOW + 6000))
    reset = CodexQuota(NOW - 3600, "pro", seven_day=QuotaWindow(99.0, NOW - 1))
    fresh = replace(hot, observed_at=NOW - 60)
    accounts = [CodexAccount("default"), CodexAccount("alpha", "AH_CX_TOKEN_alpha"), CodexAccount("beta", "x")]
    rows = agents_quota.codex_rows(accounts, {"default": hot, "alpha": reset, "beta": fresh}, {}, NOW)
    assert [(row.account, row.state, row.cap) for row in rows] == [
        ("default", "OPEN", session_bands.OPEN),
        ("alpha", "OPEN", session_bands.OPEN),
        ("beta", "OPEN", session_bands.OPEN),
    ]
    assert fresh.state_at(NOW) != "NORMAL"
    assert [row.five_hour_left for row in rows] == [None, None, 5.0]
    short = {"AGENTIHOOKS_CODEX_READING_MAX_AGE_H": "0.5"}
    [old] = agents_quota.codex_rows(accounts[:1], {"default": hot}, {}, NOW, short)
    assert (old.state, old.cap) == ("STALE", None)


def test_a_window_whose_reset_has_passed_reads_full_and_unused():
    five_passed = CodexQuota(NOW - 60, "pro", QuotaWindow(97.0, NOW), QuotaWindow(40.0, NOW + 6000))
    week_passed = CodexQuota(NOW - 60, "pro", QuotaWindow(70.0, NOW + 60), QuotaWindow(99.0, NOW - 1))
    accounts = [CodexAccount("default"), CodexAccount("alpha", "AH_CX_TOKEN_alpha")]
    rows = agents_quota.codex_rows(accounts, {"default": five_passed, "alpha": week_passed}, {}, NOW)
    assert [(row.five_hour_left, row.seven_day_left, row.state) for row in rows] == [
        (100.0, 60.0, "OPEN"),
        (30.0, 100.0, "OPEN"),
    ]
    assert (rows[0].five_hour_resets_at, rows[0].seven_day_resets_at, rows[0].observed_at) == (
        NOW,
        NOW + 6000,
        NOW - 60,
    )
    assert codex_quota._current(QuotaWindow(97.0, NOW), NOW) == QuotaWindow(used=0.0)
    assert codex_quota._current(QuotaWindow(97.0, NOW + 1), NOW) == QuotaWindow(97.0, NOW + 1)
    assert codex_quota._current(QuotaWindow(97.0), NOW) == QuotaWindow(97.0)


def test_two_accounts_render_both_windows_their_resets_and_the_reading_age():
    alpha = CodexQuota(NOW - 60, "pro", QuotaWindow(20.0, NOW + 3600), QuotaWindow(97.0, NOW + 86400))
    beta = CodexQuota(NOW - 30, "pro", QuotaWindow(70.0, NOW + 1800), QuotaWindow(40.0, NOW + 400000))
    accounts = [CodexAccount("alpha", "AH_CX_TOKEN_alpha"), CodexAccount("beta", "AH_CX_TOKEN_beta")]
    rows = agents_quota.codex_rows(accounts, {"alpha": alpha, "beta": beta}, {"alpha": 1, "beta": 2}, NOW)
    table = agents_quota.render(agents_quota.mark_next(rows, "beta"), now=NOW).splitlines()
    assert table[2].split() == [
        "1",
        "codex",
        "beta",
        agents_quota.NEXT_MARK,
        "subscription",
        "OPEN",
        "2/none",
        "-",
        "none",
        "60%",
        "30%",
        "30m",
        "60%",
        "4d15h",
        "0m",
    ]
    assert table[3].split() == [
        "2",
        "codex",
        "alpha",
        "subscription",
        "CLOSED",
        "1/0",
        "-",
        "0",
        "3%",
        "80%",
        "1h00m",
        "3%",
        "1d00h",
        "1m",
    ]


def test_the_account_open_placement_picks_next_is_marked():
    rows = [
        agents_quota.QuotaRow("codex", "alpha", "NORMAL", 0, 90.0, 80.0, None, "log", cap=6),
        agents_quota.QuotaRow("codex", "beta", "NORMAL", 0, 90.0, 80.0, None, "log", cap=6),
    ]
    marked = agents_quota.mark_next(rows, "beta")
    assert [row.selected for row in marked] == [False, True]
    assert agents_quota.mark_next(rows, "") == rows
    table = agents_quota.render(marked, now=NOW).splitlines()
    assert table[2].startswith("1  codex    alpha" + " " * 8 + "subscription")
    assert table[3].startswith("2  codex    beta (next)  subscription")


def test_next_account_is_open_placement_over_unrefused_accounts():
    env = {"AH_CX_TOKEN_alpha": "sk-refused", "AH_CX_TOKEN_beta": "at-beta"}
    pool = [CodexAccount("alpha", "AH_CX_TOKEN_alpha"), CodexAccount("beta", "AH_CX_TOKEN_beta")]
    quotas = {name: CodexQuota(NOW, "pro", seven_day=QuotaWindow(10.0, NOW + 6000)) for name in ("alpha", "beta")}
    assert agents_quota.next_account(pool, quotas, {"beta": 5}, NOW, env) == "beta"
    assert agents_quota.next_account(pool, quotas, {"beta": 6}, NOW, env) == "beta"
    spent = {**quotas, "beta": CodexQuota(NOW, "pro", seven_day=QuotaWindow(96.0, NOW + 6000))}
    assert agents_quota.next_account(pool, spent, {}, NOW, env) == ""
    assert agents_quota.next_account(pool, {}, {}, NOW, env) == ""


def test_next_account_hands_select_the_usable_pool_and_the_environment(monkeypatch):
    seen = []

    def select(pool, quotas, sessions, now, environ):
        seen.append((pool, quotas, sessions, now, environ))
        return pool[0], "open", None

    monkeypatch.setattr(codex_router, "select", select)
    env = {"AH_CX_TOKEN_alpha": "sk-refused", "AH_CX_TOKEN_beta": "at-beta"}
    pool = [CodexAccount("alpha", "AH_CX_TOKEN_alpha"), CodexAccount("beta", "AH_CX_TOKEN_beta")]
    assert agents_quota.next_account(pool, {"beta": None}, {"beta": 1}, NOW, env) == "beta"
    assert seen == [([pool[1]], {"beta": None}, {"beta": 1}, NOW, env)]


def test_the_codex_rows_mark_the_account_placement_picks_from_live_readings(monkeypatch):
    monkeypatch.setenv("AH_CX_TOKEN_alpha", "alpha-token")
    pool = [CodexAccount("default"), CodexAccount("alpha", "AH_CX_TOKEN_alpha")]
    quotas = {"alpha": CodexQuota(NOW, "pro", seven_day=QuotaWindow(10.0, NOW + 6000))}
    seen = []
    monkeypatch.setattr(codex_router, "accounts", lambda environ: pool)
    monkeypatch.setattr(codex_router, "quotas", lambda accounts, environ: quotas)
    monkeypatch.setattr(account_sessions, "codex_sessions_by_account", lambda: {"alpha": 2})
    monkeypatch.setattr(agents_quota, "api_rows", lambda source, harness, now: [])
    monkeypatch.setattr(agents_quota, "_masters", lambda harness="": {})
    monkeypatch.setattr(agents_quota, "next_account", lambda *args: seen.append(args) or "alpha")
    rows = agents_quota._codex(NOW)
    assert [(row.account, row.selected) for row in rows] == [("default", False), ("alpha", True)]
    assert seen == [(pool, quotas, {"alpha": 2}, NOW, dict(os.environ))]


def test_two_concurrent_accounts_read_count_and_place_apart(tmp_path, monkeypatch):
    now = time.time()
    home = tmp_path / "h"
    _rollout(home, ALPHA, [_event(now - 60, _windows(20.0, 97.0, int(now) + 3600, int(now) + 86400))], mtime=now - 60)
    _rollout(home, BETA, [_event(now - 30, _windows(70.0, 40.0, int(now) + 1800, int(now) + 400000))], mtime=now - 30)
    monkeypatch.setattr(codex_router, "_registry", lambda: {ALPHA: {"account": "alpha"}, BETA: {"account": "beta"}})
    root = tmp_path / "proc"
    _proc(root, 500, "codex", 1, ["codex", "--no-daemon", "-c", "a=1"], {"AH_CX_TOKEN_alpha": "x"})
    _proc(root, 501, "codex", 1, ["codex", "--no-daemon", "-c", "a=1", "exec", "ok"], {"AH_CX_TOKEN_beta": "x"})
    _proc(root, 502, "codex", 1, ["codex", "--no-daemon", "-c", "a=1"], {"AH_CX_TOKEN_beta": "x"})
    _proc(root, 503, "codex", 1, ["codex", "--no-daemon", "-c", "a=1"], {"AH_CX_TOKEN_beta": "x"})
    monkeypatch.setattr(
        codex_router, "codex_sessions_by_account", lambda: account_sessions.codex_sessions_by_account(root)
    )
    env = {"HOME": str(home), "AH_CX_TOKEN_alpha": _jwt("acct-a"), "AH_CX_TOKEN_beta": _jwt("acct-b")}
    probes = []

    def run(argv, **kwargs):
        probes.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "")

    pool = [CodexAccount("alpha", "AH_CX_TOKEN_alpha"), CodexAccount("beta", "AH_CX_TOKEN_beta")]
    readings = codex_router.quotas(pool, env)
    assert (readings["alpha"].seven_day.used, readings["alpha"].seven_day.resets_at) == (97.0, int(now) + 86400)
    assert (readings["beta"].seven_day.used, readings["beta"].five_hour.resets_at) == (40.0, int(now) + 1800)
    assert codex_router.codex_sessions_by_account() == {"alpha": 1, "beta": 3}
    launched = {}
    status = codex_router.main(["exec", "ok"], env, lambda *args: launched.update(argv=args[1], env=args[2]), run)
    assert status == 0
    assert launched["env"]["AH_CX_TOKEN_beta"] == env["AH_CX_TOKEN_beta"]
    assert "AH_CX_TOKEN_alpha" not in launched["env"]
    assert launched["env"][codex_router.ACCOUNT_ID_ENV] == "acct-b"
    assert launched["argv"][2:] == ["exec", *codex_router.bearer_overrides(), "ok"]
    assert probes == []


def test_two_concurrent_exec_launches_land_on_two_accounts_and_an_ended_run_frees_its_slot(tmp_path, monkeypatch):
    now = time.time()
    home = tmp_path / "h"
    limits = _windows(10.0, 20.0, int(now) + 3600, int(now) + 400000)
    _rollout(home, ALPHA, [_event(now - 60, limits)], mtime=now - 60)
    _rollout(home, BETA, [_event(now - 60, limits)], mtime=now - 60)
    monkeypatch.setattr(codex_router, "_registry", lambda: {ALPHA: {"account": "alpha"}, BETA: {"account": "beta"}})
    root = tmp_path / "proc"
    root.mkdir()
    monkeypatch.setattr(
        codex_router, "codex_sessions_by_account", lambda: account_sessions.codex_sessions_by_account(root)
    )
    env = {"HOME": str(home), "AH_CX_TOKEN_alpha": _jwt("acct-a"), "AH_CX_TOKEN_beta": _jwt("acct-b")}

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, "", "")

    def launch(pid):
        launched = {}
        status = codex_router.main(["exec", "ok"], env, lambda *args: launched.update(argv=args[1], env=args[2]), run)
        assert status == 0
        _proc(root, pid, "codex", 1, launched["argv"], launched["env"])
        return account_sessions.session_account(pid, root)

    first = launch(600)
    second = launch(601)
    assert {first, second} == {"alpha", "beta"}
    assert account_sessions.codex_sessions_by_account(root) == {"alpha": 1, "beta": 1}
    shutil.rmtree(root / "600")
    assert account_sessions.codex_sessions_by_account(root) == {second: 1}
    assert launch(602) == first


def test_probes_and_classifier_calls_hold_no_slot_while_a_routed_launch_inside_one_does(tmp_path, monkeypatch):
    internal = []

    def run(argv, **kwargs):
        internal.append((argv, kwargs["env"]))
        return subprocess.CompletedProcess(argv, 1, "", "")

    env = {"HOME": str(tmp_path), "AH_CX_TOKEN_alpha": _jwt("acct-a")}
    monkeypatch.setattr(codex_router.codex_usage, "read", lambda *a, **k: None)
    assert codex_router.probe(CodexAccount("alpha", "AH_CX_TOKEN_alpha"), env, run) is None
    monkeypatch.setattr(fallbacks.subprocess, "run", run)
    with pytest.raises(BackendFailure):
        fallbacks._run(["codex", "--no-daemon", "exec", "ok"], SimpleNamespace(wire=dict), tmp_path)
    monkeypatch.setattr(codex_router, "_registry", dict)
    routed = {}
    inside = {**env, account_sessions.INTERNAL_RUN: "1"}

    def launch(*args):
        routed.update(argv=args[1], env=args[2])

    assert codex_router.main(["--route", "alpha", "exec", "ok"], inside, launch, run) == 0
    assert [argv[-2:] for argv, _ in internal][2:] == []
    root = tmp_path / "proc"
    for pid, (argv, child) in enumerate([*internal, (routed["argv"], routed["env"])], start=800):
        _proc(root, pid, "codex", 1, argv, child)
    assert account_sessions.codex_sessions_by_account(root) == {"alpha": 1}


def test_a_date_only_timestamp_needs_its_z_suffix_replaced_to_parse() -> None:
    limits = _windows(10.0, 20.0, NOW + 60, NOW + 6000)
    event = json.dumps(
        {"timestamp": "2026-01-01Z", "type": "event_msg", "payload": {"type": "token_count", "rate_limits": limits}}
    )
    quota = codex_quota.parse_event(event)
    assert quota is not None
    assert quota.five_hour == QuotaWindow(used=10.0, resets_at=NOW + 60)
