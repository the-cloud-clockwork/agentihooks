import errno
import fcntl
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import claude_quota_balancer as balancer
from scripts import claude_usage, session_bands
from scripts.routing import place
from scripts.routing.slots import API, API_UNBOUNDED, INTERACTIVE, SUBSCRIPTION


def _stream(account_usage: float, weekly_usage: float, fable_usage: float | None = None) -> str:
    windows = {
        "five_hour": {"utilization": account_usage, "resetsAt": 4600},
        "seven_day": {"utilization": weekly_usage, "resetsAt": 91000},
    }
    if fable_usage is not None:
        windows["seven_day_overage_included"] = {"utilization": fable_usage, "resetsAt": 91000}
    events = [
        {"type": "system", "subtype": "init", "model": "claude-haiku-4-5-20251001"},
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": "allowed_warning" if max(weekly_usage, fable_usage or 0) >= 0.75 else "allowed",
                "unifiedWindows": windows,
            },
        },
        {
            "type": "result",
            "usage": {
                "input_tokens": 10,
                "cache_creation_input_tokens": 990,
                "cache_read_input_tokens": 0,
            },
            "modelUsage": {"claude-haiku-4-5-20251001": {"contextWindow": 200000}},
        },
    ]
    return "\n".join(json.dumps(event) for event in events)


def test_discovers_dynamic_token_names_without_exposing_values():
    credentials = balancer.discover_credentials(
        {
            "AH_CC_TOKEN_ZED": "secret-z",
            "AH_CC_TOKEN_ALPHA": "secret-a",
            "AH_CC_TOKEN_EMPTY": "",
            "CC_TOKEN_0": "old-secret",
        }
    )

    assert [credential.account for credential in credentials] == ["ALPHA", "ZED"]
    assert "secret" not in repr(credentials)


def test_account_metadata_slug_selects_exact_environment_suffix():
    credentials = [
        balancer.Credential("AH_CC_TOKEN_ALPHA", "secret-a"),
        balancer.Credential("AH_CC_TOKEN_ALPHA_2", "secret-b"),
    ]

    assert balancer.credential_for_slug(credentials, "ALPHA").env_name == "AH_CC_TOKEN_ALPHA"
    try:
        balancer.credential_for_slug(credentials, "MISSING")
    except balancer.RoutingError as exc:
        assert "available: ALPHA, ALPHA_2" in str(exc)
    else:
        raise AssertionError("missing suffix should fail")


def test_ranks_by_the_tightest_quota_window():
    high = balancer.parse_probe("HIGH", _stream(0.99, 0.30), 100)
    reduce = balancer.parse_probe("REDUCE", _stream(0.10, 0.70), 100)
    drain = balancer.parse_probe("DRAIN", _stream(0.05, 0.96), 100)

    ranked = balancer.rank_results([drain, reduce, high])

    assert [(result.account, result.state, result.margin) for result in ranked] == [
        ("HIGH", "NORMAL", 70.0),
        ("REDUCE", "REDUCE", 30.0),
        ("DRAIN", "DRAIN", 4.0),
    ]
    assert high.context_used == 1000
    assert high.context_capacity == 200000


def test_fable_mode_includes_separate_quota_in_margin_and_table():
    result = balancer.parse_probe("FABLE", _stream(0.99, 0.30, 0.85), 100, include_fable=True)

    assert result.fable.remaining == 15.0
    assert result.margin == 15.0
    assert result.state == "DRAIN_SOON"
    table = balancer.render_table([result], now=1000, include_fable=True)
    assert "FABLE LEFT" in table
    assert "FABLE RESET" in table
    assert "15%" in table


def test_an_email_named_account_is_discovered_routed_and_shown():
    from scripts.account_names import token_env

    name = token_env("NESTOR.COLT@GMAIL.COM")
    credentials = balancer.discover_credentials({name: "tok-a", "AH_CC_TOKEN_other": "tok-b"})

    assert [credential.account for credential in credentials] == ["nestor_coltatgmail_com", "other"]
    assert balancer.credential_for_slug(credentials, "nestor_coltatgmail_com").env_name == name
    result = balancer.parse_probe("nestor_coltatgmail_com", _stream(0.20, 0.30), 100)
    table = balancer.render_table([result], now=1000, sessions={"nestor_coltatgmail_com": 2})
    row = next(line for line in table.splitlines() if " nestor_coltatgmail_com " in line)
    assert " 2/" in row and "80%" in row


def test_a_dashed_controller_key_routes_to_the_hive_underscore_slot() -> None:
    environ = {"AH_CC_TOKEN_nestorcoltathotmail_com": "tok-a", "AH_CC_TOKEN_other": "tok-b"}

    decision = balancer.forced(environ, "nestorcoltathotmail-com")

    assert decision.credential is not None
    assert decision.credential.env_name == "AH_CC_TOKEN_nestorcoltathotmail_com"
    assert decision.credential.account == "nestorcoltathotmail_com"


def test_probe_passes_only_selected_oauth_token(monkeypatch):
    observed = {}

    def run(command, **kwargs):
        observed["command"] = command
        observed["env"] = kwargs["env"]
        return subprocess.CompletedProcess(command, 0, _stream(0.20, 0.30), "")

    def unreachable(*args, **kwargs):
        raise claude_usage.Unreachable

    monkeypatch.setattr(claude_usage, "probe", unreachable)
    monkeypatch.setattr(balancer.subprocess, "run", run)
    credential = balancer.Credential("AH_CC_TOKEN_ALPHA", "selected-secret")
    result = balancer.probe_credential(
        credential,
        "haiku",
        10,
        {
            "AH_CC_TOKEN_ALPHA": "selected-secret",
            "AH_CC_TOKEN_BETA": "peer-secret",
            "ANTHROPIC_API_KEY": "api-secret",
            "PATH": "/bin",
        },
    )

    assert result.state == "NORMAL"
    assert observed["env"] == {"PATH": "/bin", "CLAUDE_CODE_OAUTH_TOKEN": "selected-secret"}
    assert "selected-secret" not in observed["command"]


def test_probes_run_concurrently_with_three_workers(monkeypatch):
    barrier = threading.Barrier(3)

    def probe(credential, *args, **kwargs):
        barrier.wait(timeout=5)
        return balancer.parse_probe(credential.account, _stream(0.20, 0.30), 100)

    monkeypatch.setattr(balancer, "probe_credential", probe)
    credentials = [balancer.Credential(f"AH_CC_TOKEN_{name}", "secret") for name in ("A", "B", "C")]

    results = balancer.probe_credentials(credentials, "haiku", 10, {})

    assert [result.account for result in results] == ["A", "B", "C"]


def test_table_orders_margin_and_shows_resets():
    high = balancer.parse_probe("HIGH", _stream(0.99, 0.30), 100)
    drain = balancer.parse_probe("DRAIN", _stream(0.05, 0.96), 200)

    table = balancer.render_table([drain, high], now=1000)

    assert table.index("HIGH") < table.index("DRAIN")
    assert "70%" in table
    assert "1h00m" in table
    assert "5H LEFT" in table
    assert "7D LEFT" in table
    assert "ROUTING LEFT" in table
    assert "20%/80%" not in table
    assert "5%/95%" not in table
    assert "MODEL" not in table
    assert "LATENCY" not in table
    assert "PROBE CTX" not in table
    assert "FABLE LEFT" not in table


def test_dry_run_prints_total_execution_time(monkeypatch, capsys):
    result = balancer.parse_probe("ALPHA", _stream(0.20, 0.30, 0.40), 100, include_fable=True)
    elapsed = iter([10.0, 12.345])
    monkeypatch.setattr(sys, "argv", ["claude_quota_balancer.py", "--dry-run", "--fable"])
    monkeypatch.setattr(
        balancer, "discover_credentials", lambda environ: [balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")]
    )

    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([result], "live"))
    monkeypatch.setattr(balancer.time, "monotonic", lambda: next(elapsed))

    assert balancer.main() == 0
    output = capsys.readouterr().out
    assert "Dry-run execution time: 2.35s (accounts=1, max_workers=1, source=live)" in output
    assert "FABLE LEFT" in output


def test_cache_reuses_fresh_results_and_probes_new_accounts(monkeypatch, tmp_path):
    calls = []

    def probe(credentials, *args, **kwargs):
        calls.append([credential.account for credential in credentials])
        return [balancer.parse_probe(credential.account, _stream(0.20, 0.30), 100) for credential in credentials]

    monkeypatch.setattr(balancer, "probe_credentials", probe)
    cache = tmp_path / "cache.json"
    alpha = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret-a")
    beta = balancer.Credential("AH_CC_TOKEN_BETA", "secret-b")

    first, first_source = balancer.collect_results([alpha], cache_file=cache, environ={}, now=1000)
    second, second_source = balancer.collect_results([alpha], cache_file=cache, environ={}, now=1030)
    third, third_source = balancer.collect_results([alpha, beta], cache_file=cache, environ={}, now=1040)

    assert [result.account for result in first] == ["ALPHA"]
    assert [result.account for result in second] == ["ALPHA"]
    assert [result.account for result in third] == ["ALPHA", "BETA"]
    assert (first_source, second_source, third_source) == ("live", "cached", "live")
    assert calls == [["ALPHA"], ["BETA"]]
    assert "secret" not in cache.read_text()


def test_cache_refreshes_after_quota_reset(monkeypatch, tmp_path):
    calls = []

    def probe(credentials, *args, **kwargs):
        calls.append([credential.account for credential in credentials])
        return [balancer.parse_probe(credential.account, _stream(0.20, 0.30), 100) for credential in credentials]

    monkeypatch.setattr(balancer, "probe_credentials", probe)
    cache = tmp_path / "cache.json"
    credential = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")

    balancer.collect_results([credential], cache_file=cache, environ={}, now=4550)
    _, source = balancer.collect_results([credential], cache_file=cache, environ={}, now=4601)

    assert source == "live"
    assert calls == [["ALPHA"], ["ALPHA"]]


def test_a_revoked_account_is_cached_and_shown_as_revoked(monkeypatch, tmp_path):
    calls = []

    def probe(credentials, *args, **kwargs):
        calls.append([credential.account for credential in credentials])
        return [balancer.revoked_result(credential.account, 100) for credential in credentials]

    monkeypatch.setattr(balancer, "probe_credentials", probe)
    cache = tmp_path / "cache.json"
    credential = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")

    first, _ = balancer.collect_results([credential], cache_file=cache, environ={}, now=1000)
    second, source = balancer.collect_results([credential], cache_file=cache, environ={}, now=1030)

    assert (source, calls) == ("cached", [["ALPHA"]])
    assert [(r.provider_status, r.state, r.margin) for r in second] == [("revoked", "REVOKED", 0.0)]
    assert balancer.account_cap(second[0], 1030) == 0
    assert second[0].five_hour == second[0].seven_day == balancer.QuotaWindow()
    assert [result.state for result in balancer.rank_results([*first, *second])] == ["REVOKED", "REVOKED"]


def _revoked_stream(status: int) -> str:
    events = [
        {"type": "system", "subtype": "api_retry", "error": "authentication_failed", "error_status": status},
        {"type": "result", "is_error": True, "api_error_status": status, "result": "Failed to authenticate"},
    ]
    return "\n".join(json.dumps(event) for event in events)


@pytest.mark.parametrize("returncode", [0, 1])
def test_the_cli_probe_reads_a_revoked_token_as_revoked(monkeypatch, returncode):
    monkeypatch.setattr(
        balancer.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, returncode, _revoked_stream(401), ""),
    )
    credential = balancer.Credential("AH_CC_TOKEN_A", "tok-a")
    found = balancer.probe_credential(credential, "fable", 60, {}, include_fable=True)
    assert (found.account, found.provider_status, found.state, found.error) == (
        "A",
        "revoked",
        "REVOKED",
        balancer.REVOKED_ERROR,
    )
    assert found.latency_ms is not None


@pytest.mark.parametrize(
    "output",
    [
        "",
        "not json\n[1, 2]",
        json.dumps({"type": "result", "api_error_status": 500}),
        json.dumps({"type": "result", "api_error_status": 403}),
        json.dumps({"type": "system", "error_status": 401}),
        json.dumps({"type": "assistant", "error": "rate_limit"}),
    ],
)
def test_only_a_401_api_error_reads_as_rejected(output):
    assert not balancer.auth_rejected(output)
    assert balancer.auth_rejected(output + "\n" + json.dumps({"api_error_status": 401}))


def test_a_revoked_login_with_no_api_status_reads_as_rejected():
    revoked = json.dumps({"type": "assistant", "error": "authentication_failed", "api_error_status": None})
    assert balancer.auth_rejected(revoked)


def test_corrupt_cache_is_replaced(monkeypatch, tmp_path):
    cache = tmp_path / "cache.json"
    cache.write_text("{broken")
    credential = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")
    monkeypatch.setattr(
        balancer,
        "probe_credentials",
        lambda credentials, *args, **kwargs: [
            balancer.parse_probe(item.account, _stream(0.20, 0.30), 100) for item in credentials
        ],
    )

    results, source = balancer.collect_results([credential], cache_file=cache, environ={}, now=1000)

    assert source == "live"
    assert results[0].account == "ALPHA"
    assert json.loads(cache.read_text())["version"] == 1


def _probe_into(calls: list[list[str]]) -> Callable[..., list[balancer.ProbeResult]]:
    def probe(credentials: list[balancer.Credential], *args: object, **kwargs: object) -> list[balancer.ProbeResult]:
        calls.append([credential.account for credential in credentials])
        return [balancer.parse_probe(credential.account, _stream(0.20, 0.30), 100) for credential in credentials]

    return probe


def _refuse_lock_open(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    opened = Path.open

    def refuse(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name.endswith(".lock"):
            raise OSError(code, os.strerror(code), str(self))
        return opened(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", refuse)


def _free(lock: Path) -> bool:
    with lock.open("a+", encoding="utf-8") as other:
        try:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


@pytest.mark.feature("quota-probe-blocks-no-reader")
def test_a_refresh_holds_only_the_lock_of_the_refreshers_while_it_probes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache = tmp_path / "state" / "home" / "claude-router-cache.json"
    readers, refreshers = (cache.with_name(f"claude-router-cache.json{end}") for end in (".lock", ".probe.lock"))
    free: list[tuple[bool, bool]] = []

    def probe(credentials: list[balancer.Credential], *args: object, **kwargs: object) -> list[balancer.ProbeResult]:
        free.append((_free(readers), _free(refreshers)))
        return [balancer.parse_probe(credential.account, _stream(0.20, 0.30), 100) for credential in credentials]

    monkeypatch.setattr(balancer, "probe_credentials", probe)
    credential = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")

    results, source = balancer.collect_results([credential], cache_file=cache, environ={}, now=1000)

    assert (source, [result.account for result in results]) == ("live", ["ALPHA"])
    assert free == [(True, False)]
    assert (_free(readers), _free(refreshers)) == (True, True)
    assert [(at, result.account) for at, result in balancer.cached_observations(cache_file=cache)] == [
        (1000.0, "ALPHA")
    ]


@pytest.mark.feature("quota-probe-blocks-no-reader")
def test_a_reading_written_during_a_probe_outlives_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    (tmp_path / "claude-router-cache.json").write_text("{}")
    credentials = [balancer.Credential("AH_CC_TOKEN_alpha", "a"), balancer.Credential("AH_CC_TOKEN_beta", "b")]

    def probe(asked: list[balancer.Credential], *args: object, **kwargs: object) -> list[balancer.ProbeResult]:
        balancer.record_model_refusal("alpha", 2_000_000_000, {}, environ)
        return [balancer.parse_probe(credential.account, _stream(0.20, 0.30), 100) for credential in asked]

    monkeypatch.setattr(balancer, "probe_credentials", probe)

    balancer.collect_results(credentials, include_fable=True, environ=environ, now=1000)

    kept = {
        result.account: result.state for _, result in balancer.cached_observations(include_fable=True, environ=environ)
    }
    assert kept["alpha"] == "LIMIT"
    assert set(kept) == {"alpha", "beta"}


@pytest.mark.feature("quota-probe-blocks-no-reader")
def test_a_refresher_that_waited_for_another_uses_what_it_wrote(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache = tmp_path / "claude-router-cache.json"
    credential = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")
    probing, go_on = threading.Event(), threading.Event()
    calls: list[int] = []

    def probe(credentials: list[balancer.Credential], *args: object, **kwargs: object) -> list[balancer.ProbeResult]:
        calls.append(len(credentials))
        probing.set()
        assert go_on.wait(10)
        return [balancer.parse_probe(item.account, _stream(0.20, 0.30), 100) for item in credentials]

    monkeypatch.setattr(balancer, "probe_credentials", probe)
    sources: list[str] = []

    def collect() -> None:
        sources.append(balancer.collect_results([credential], cache_file=cache, environ={}, now=1000)[1])

    first, second = threading.Thread(target=collect), threading.Thread(target=collect)
    first.start()
    assert probing.wait(10)
    second.start()
    go_on.set()
    first.join(10)
    second.join(10)

    assert calls == [1]
    assert sorted(sources) == ["cached", "live"]


@pytest.mark.feature("claude-router-cache-lock-read-only-home")
def test_a_router_cache_lock_error_other_than_a_read_only_home_still_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache = tmp_path / "claude-router-cache.json"
    monkeypatch.setattr(balancer, "probe_credentials", _probe_into([]))
    _refuse_lock_open(monkeypatch, errno.EACCES)

    with pytest.raises(PermissionError):
        balancer.cached_observations(cache_file=cache)
    with pytest.raises(PermissionError):
        balancer.collect_results([balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")], cache_file=cache, environ={})
    assert not cache.exists()


@pytest.mark.feature("claude-router-cache-lock-read-only-home")
def test_a_read_only_router_cache_lock_still_reads_the_cached_observations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache = tmp_path / "claude-router-cache.json"
    monkeypatch.setattr(balancer, "probe_credentials", _probe_into([]))
    balancer.collect_results(
        [balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")], cache_file=cache, environ={}, now=1000
    )
    _refuse_lock_open(monkeypatch, errno.EROFS)

    observed = balancer.cached_observations(cache_file=cache)

    assert [(at, result.account) for at, result in observed] == [(1000.0, "ALPHA")]


@pytest.mark.feature("claude-router-cache-lock-read-only-home")
def test_a_read_only_router_cache_lock_refreshes_without_writing_the_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache = tmp_path / "home" / "claude-router-cache.json"
    calls: list[list[str]] = []
    monkeypatch.setattr(balancer, "probe_credentials", _probe_into(calls))
    alpha = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret-a")
    beta = balancer.Credential("AH_CC_TOKEN_BETA", "secret-b")
    balancer.collect_results([alpha], cache_file=cache, environ={}, now=1000)
    written = cache.read_bytes()
    _refuse_lock_open(monkeypatch, errno.EROFS)

    results, source = balancer.collect_results([alpha, beta], cache_file=cache, environ={}, now=1030)

    assert (source, [result.account for result in results]) == ("live", ["ALPHA", "BETA"])
    assert calls == [["ALPHA"], ["BETA"]]
    assert cache.read_bytes() == written
    assert sorted(path.name for path in cache.parent.iterdir()) == [
        "claude-router-cache.json",
        "claude-router-cache.json.lock",
        "claude-router-cache.json.probe.lock",
    ]


@pytest.mark.feature("claude-router-cache-lock-read-only-home")
def test_a_router_cache_in_a_missing_read_only_folder_reads_as_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def refuse(self: Path, *args: Any, **kwargs: Any) -> None:
        raise OSError(errno.EROFS, os.strerror(errno.EROFS), str(self))

    monkeypatch.setattr(Path, "mkdir", refuse)

    assert balancer.cached_observations(cache_file=tmp_path / "missing" / "claude-router-cache.json") == []


def test_selection_fails_closed_when_every_week_is_under_five_percent(monkeypatch, tmp_path):
    result = balancer.parse_probe("ALPHA", _stream(0.10, 0.96), 100)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([result], "live"))

    with pytest.raises(balancer.RoutingError, match="free session under its quota band") as raised:
        balancer.select_credential({"AH_CC_TOKEN_ALPHA": "secret"}, cache_file=tmp_path / "cache.json", now=1000)
    assert raised.value.results == [result]


def test_the_week_floor_is_five_percent_left(monkeypatch, tmp_path):
    floor = balancer.parse_probe("FLOOR", _stream(0.10, 0.95), 100)
    under = balancer.parse_probe("UNDER", _stream(0.10, 0.951), 100)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([under, floor], "live"))

    decision = balancer.select_credential(
        {"AH_CC_TOKEN_FLOOR": "floor-secret", "AH_CC_TOKEN_UNDER": "under-secret"},
        cache_file=tmp_path / "cache.json",
        now=1000,
    )

    assert decision.credential.env_name == "AH_CC_TOKEN_FLOOR"
    assert (decision.sessions, decision.max_sessions) == (0, session_bands.OPEN)
    assert not balancer.is_routable(under, now=1000)
    assert balancer.is_routable(floor, now=1000)


def test_selection_reports_the_account_against_its_band_cap(monkeypatch, tmp_path):
    low = balancer.parse_probe("LOW", _stream(0.40, 0.60), 100)
    high = balancer.parse_probe("HIGH", _stream(0.20, 0.30), 100)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([low, high], "cached"))

    decision = balancer.select_credential(
        {"AH_CC_TOKEN_LOW": "low-secret", "AH_CC_TOKEN_HIGH": "high-secret"},
        cache_file=tmp_path / "cache.json",
        sessions={"HIGH": 1},
        now=1000,
    )

    assert decision.credential.env_name == "AH_CC_TOKEN_LOW"
    assert decision.source == "cached"
    assert "low-secret" not in repr(decision)
    assert balancer.format_selection(decision) == (
        f"[agenti] account=LOW routing_left=40% 5h_left=60% 7d_left=40% sessions=0/{session_bands.OPEN} source=cached"
    )


def test_fable_detection_prefers_explicit_model_then_settings(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"model": "claude-fable-5"}))

    assert balancer.route_requires_fable([], settings)
    assert balancer.route_requires_fable(["--model", "fable"], Path("/missing"))
    assert balancer.route_requires_fable(["--model=claude-fable-5"], Path("/missing"))
    assert not balancer.route_requires_fable(["--model", "sonnet"], settings)


def test_fable_selection_requires_fable_window(monkeypatch, tmp_path):
    incomplete = balancer.parse_probe("ALPHA", _stream(0.20, 0.30), 100, include_fable=True)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([incomplete], "live"))

    try:
        balancer.select_credential(
            {"AH_CC_TOKEN_ALPHA": "secret"},
            include_fable=True,
            cache_file=tmp_path / "cache.json",
        )
    except balancer.RoutingError:
        pass
    else:
        raise AssertionError("Fable routing should require the Fable quota window")


def test_account_metadata_captures_all_json_and_redacts_tokens(monkeypatch):
    credential = balancer.Credential("AH_CC_TOKEN_ALPHA", "oauth-secret")
    stdout = "\n".join(
        [
            json.dumps({"type": "system", "subtype": "init", "apiKeySource": "oauth", "value": "oauth-secret"}),
            json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}),
            "not-json oauth-secret",
        ]
    )

    def run(command, **kwargs):
        assert "--include-partial-messages" in command
        return subprocess.CompletedProcess(command, 0, stdout, "stderr oauth-secret")

    monkeypatch.setattr(balancer.subprocess, "run", run)

    metadata = balancer.collect_account_metadata(
        [credential],
        environ={"AH_CC_TOKEN_ALPHA": "oauth-secret"},
    )

    encoded = json.dumps(metadata)
    assert "oauth-secret" not in encoded
    account = metadata["accounts"][0]
    assert account["events"][0]["subtype"] == "init"
    assert account["events"][1]["type"] == "rate_limit_event"
    assert account["non_json_stdout"] == ["not-json <redacted>"]
    assert account["stderr"] == "stderr <redacted>"


def test_show_account_metadata_prints_json_instead_of_table(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["claude_quota_balancer.py", "--show-account-metadata=ALPHA"])
    monkeypatch.setattr(
        balancer,
        "discover_credentials",
        lambda environ: [balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")],
    )
    payload = {
        "schema_version": 1,
        "generated_at": "now",
        "probe_model": "haiku",
        "account_count": 1,
        "accounts": [{"account": "ALPHA", "return_code": 0, "events": [{"type": "system"}]}],
    }
    observed = {}

    def collect(credentials, **kwargs):
        observed["accounts"] = [credential.account for credential in credentials]
        return payload

    monkeypatch.setattr(balancer, "collect_account_metadata", collect)

    assert balancer.main() == 0
    output = json.loads(capsys.readouterr().out)
    assert output == payload
    assert observed == {"accounts": ["ALPHA"]}


def test_session_account_matches_oauth_token_before_sole_token():
    credentials = [
        balancer.Credential("AH_CC_TOKEN_ALPHA", "secret-a"),
        balancer.Credential("AH_CC_TOKEN_BETA", "secret-b"),
    ]

    by_env = balancer.identify_session_account({"CLAUDE_CODE_OAUTH_TOKEN": "secret-b"}, credentials)
    by_ancestor = balancer.identify_session_account({"AH_CC_TOKEN_ALPHA": "secret-a"}, credentials, "secret-b")
    sole = balancer.identify_session_account({"AH_CC_TOKEN_ALPHA": "secret-a"}, credentials)
    unmatched = balancer.identify_session_account({}, credentials, "other")
    unrouted = balancer.identify_session_account({"AH_CC_TOKEN_ALPHA": "a", "AH_CC_TOKEN_BETA": "b"}, credentials)

    assert by_env == balancer.SessionAccount("BETA", "oauth-token")
    assert by_ancestor == balancer.SessionAccount("BETA", "oauth-token")
    assert sole == balancer.SessionAccount("ALPHA", "sole-token")
    assert unmatched == balancer.SessionAccount("", "oauth-token-unmatched")
    assert unrouted == balancer.SessionAccount("", "unrouted")


@pytest.mark.skipif(not Path("/proc/self/stat").is_file(), reason="requires /proc")
def test_ancestor_oauth_token_reads_nearest_parent_process():
    grandchild = (
        "from scripts.claude_quota_balancer import ancestor_oauth_token; print(ancestor_oauth_token() == 'canary')"
    )
    child = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {grandchild!r}], env={{'PATH': ''}}, cwd={str(Path.cwd())!r})"
    env = {"CLAUDE_CODE_OAUTH_TOKEN": "canary", "PYTHONPATH": str(Path(__file__).parents[1])}

    completed = subprocess.run([sys.executable, "-c", child], env=env, capture_output=True, text=True, check=True)

    assert completed.stdout.strip() == "True"


def test_probing_one_account_keeps_other_cached_accounts(monkeypatch, tmp_path):
    monkeypatch.setattr(
        balancer,
        "probe_credentials",
        lambda credentials, *args, **kwargs: [
            balancer.parse_probe(item.account, _stream(0.20, 0.30), 100) for item in credentials
        ],
    )
    cache = tmp_path / "cache.json"
    alpha = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret-a")
    beta = balancer.Credential("AH_CC_TOKEN_BETA", "secret-b")

    balancer.collect_results([alpha, beta], cache_file=cache, environ={}, now=1000)
    monkeypatch.setattr(balancer.operator_env, "fill", lambda environ: environ.update(AH_CC_TOKEN_BETA="secret-b"))
    (tmp_path / ".env").write_text("")
    balancer.collect_results(
        [alpha], cache_file=cache, environ={"AGENTIHOOKS_HOME": str(tmp_path)}, refresh=True, now=1100
    )
    observations = balancer.cached_observations(cache_file=cache)

    assert sorted((result.account, seen) for seen, result in observations) == [("ALPHA", 1100.0), ("BETA", 1000.0)]


def test_a_refresh_drops_cached_accounts_whose_token_is_gone_in_every_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(
        balancer,
        "probe_credentials",
        lambda credentials, *args, **kwargs: [
            balancer.parse_probe(item.account, _stream(0.20, 0.30), 100) for item in credentials
        ],
    )
    cache = tmp_path / "cache.json"
    reading = balancer._result_data(balancer.parse_probe("GONE", _stream(0.20, 0.30), 100))
    stale = {"AH_CC_TOKEN_GONE": {"observed_at": 990.0, "result": reading}}
    modes = {"normal": {"accounts": stale}, "fable": {"accounts": stale}, "broken": "x", "odd": {"accounts": "x"}}
    cache.write_text(json.dumps({"version": 1, "modes": modes}))
    alpha = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret-a")
    (tmp_path / ".env").write_text("")
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    monkeypatch.setattr(balancer.operator_env, "fill", lambda filled: filled.update(AH_CC_TOKEN_KEPT="secret-k"))

    balancer.collect_results([alpha], cache_file=cache, environ=environ, now=1000)

    assert environ == {"AGENTIHOOKS_HOME": str(tmp_path)}
    modes = json.loads(cache.read_text())["modes"]
    assert (modes.pop("broken"), modes.pop("odd")) == ("x", {"accounts": "x"})
    assert {mode: sorted(data["accounts"]) for mode, data in modes.items()} == {
        "normal": ["AH_CC_TOKEN_ALPHA"],
        "fable": [],
    }
    assert [result.account for _, result in balancer.cached_observations(cache_file=cache)] == ["ALPHA"]
    assert balancer.cached_observations(include_fable=True, cache_file=cache) == []


@pytest.mark.parametrize("env_file", [False, True])
def test_a_refresh_keeps_every_cached_account_without_env_files_or_found_tokens(monkeypatch, tmp_path, env_file):
    monkeypatch.setattr(
        balancer,
        "probe_credentials",
        lambda credentials, *args, **kwargs: [
            balancer.parse_probe(item.account, _stream(0.20, 0.30), 100) for item in credentials
        ],
    )
    cache = tmp_path / "cache.json"
    reading = balancer._result_data(balancer.parse_probe("GONE", _stream(0.20, 0.30), 100))
    stale = {"AH_CC_TOKEN_GONE": {"observed_at": 990.0, "result": reading}}
    cache.write_text(json.dumps({"version": 1, "modes": {"normal": {"accounts": stale}}}))
    if env_file:
        (tmp_path / ".env").write_text("")
    fills = []
    monkeypatch.setattr(balancer.operator_env, "fill", lambda filled: fills.append(sorted(filled)))
    alpha = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret-a")

    balancer.collect_results([alpha], cache_file=cache, environ={"AGENTIHOOKS_HOME": str(tmp_path)}, now=1000)

    accounts = json.loads(cache.read_text())["modes"]["normal"]["accounts"]
    assert sorted(accounts) == ["AH_CC_TOKEN_ALPHA", "AH_CC_TOKEN_GONE"]
    assert fills == ([["AGENTIHOOKS_HOME"]] if env_file else [])


def test_table_marks_current_account_and_cache_age():
    alpha = balancer.parse_probe("ALPHA", _stream(0.20, 0.30), 100)
    beta = balancer.parse_probe("BETA", _stream(0.10, 0.40), 100)

    table = balancer.render_table(
        [alpha, beta], now=1000, marks=balancer.RowMarks(current="BETA"), observed={"ALPHA": 400, "BETA": 1000}
    )

    assert "BETA (current)" in table
    assert "ALPHA (current)" not in table
    assert "AGE" in table
    assert "10m" in table


def test_get_current_balance_skill_runs_the_current_flag():
    skill = Path(__file__).parents[1] / "profiles" / "package" / "skills" / "get-agents-quota" / "SKILL.md"
    text = skill.read_text()

    assert "name: get-agents-quota" in text
    assert "agentihooks balance --current" in text


def _three(monkeypatch):
    best = balancer.parse_probe("BEST", _stream(0.10, 0.20), 100)
    mid = balancer.parse_probe("MID", _stream(0.30, 0.40), 100)
    low = balancer.parse_probe("LOW", _stream(0.50, 0.70), 100)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([low, mid, best], "cached"))
    return {"AH_CC_TOKEN_BEST": "b", "AH_CC_TOKEN_MID": "m", "AH_CC_TOKEN_LOW": "l"}


def _pick(env, tmp_path, sessions=None, **kwargs):
    return balancer.select_credential(env, cache_file=tmp_path / "c.json", sessions=sessions, now=1000, **kwargs)


def test_the_account_with_the_fewest_live_sessions_wins(monkeypatch, tmp_path):
    env = _three(monkeypatch)

    decision = _pick(env, tmp_path, {"BEST": 2, "MID": 1})

    assert decision.result.account == "LOW"
    assert balancer.format_selection(decision) == (
        f"[agenti] account=LOW routing_left=30% 5h_left=50% 7d_left=30% sessions=0/{session_bands.OPEN} source=cached"
    )


def test_ties_go_in_account_order_and_a_full_band_yields(monkeypatch, tmp_path):
    env = _three(monkeypatch)

    assert _pick(env, tmp_path).result.account == "BEST"
    assert _pick(env, tmp_path, {"BEST": 2, "MID": 1, "LOW": 4}).result.account == "MID"


def test_equal_sessions_go_to_the_account_whose_week_resets_soonest(monkeypatch, tmp_path):
    five = balancer.QuotaWindow(used=10, resets_at=5000)
    results = [
        balancer.ProbeResult(name, "allowed", "NORMAL", 50, five, balancer.QuotaWindow(used=50, resets_at=reset))
        for name, reset in (("A", 90000), ("B", 3000), ("C", None), ("D", 999))
    ]
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: (results, "cached"))
    env = {f"AH_CC_TOKEN_{name}": name.lower() for name in "ABCD"}

    assert _pick(env, tmp_path).result.account == "B"
    assert _pick(env, tmp_path, {"B": 1}).result.account == "A"
    assert _pick(env, tmp_path, {"A": 1, "B": 1}).result.account == "C"
    assert _pick(env, tmp_path, {"A": 1, "B": 1, "C": 1}).result.account == "D"


def test_an_account_at_the_five_hour_margin_spends_last_until_its_window_resets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    week = balancer.QuotaWindow(used=50, resets_at=3000)
    other = balancer.ProbeResult(
        "B", "allowed", "NORMAL", 50, balancer.QuotaWindow(used=10), balancer.QuotaWindow(used=50, resets_at=90000)
    )
    tired = balancer.ProbeResult("T", "allowed", "NORMAL", 5, balancer.QuotaWindow(used=100), week)
    env = {f"AH_CC_TOKEN_{name}": name.lower() for name in "BT"}

    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([tired, other], "cached"))
    assert _pick(env, tmp_path).result.account == "T"
    rested = balancer.ProbeResult("T", "allowed", "NORMAL", 100, balancer.QuotaWindow(used=0), week)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([rested, other], "cached"))
    assert _pick(env, tmp_path).result.account == "T"


def test_every_account_at_its_band_cap_refuses_the_launch(monkeypatch, tmp_path):
    env = _three(monkeypatch)

    with pytest.raises(balancer.RoutingError, match="free session under its quota band"):
        _pick(env, tmp_path, dict.fromkeys(("BEST", "MID", "LOW"), session_bands.OPEN))


def test_excluded_account_is_never_selected(monkeypatch, tmp_path):
    env = _three(monkeypatch)

    assert _pick(env, tmp_path, exclude=["BEST"]).result.account == "LOW"
    with pytest.raises(balancer.RoutingError, match="outside BEST, LOW, MID"):
        _pick(env, tmp_path, exclude=["BEST", "MID", "LOW"])


def test_table_shows_live_sessions_against_each_band_cap():
    alpha = balancer.parse_probe("alpha", _stream(0.10, 0.20), 100)
    spent = balancer.parse_probe("spent", _stream(0.10, 0.99), 100)
    broken = balancer._error_result("broken", "probe failed")

    table = balancer.render_table([alpha, spent, broken], now=0, sessions={"alpha": 1, "unrouted": 2})
    rows = {line.split()[1]: line for line in table.splitlines()[2:5]}

    assert "SESSIONS" in table.splitlines()[0]
    assert " 1/none " in rows["alpha"]
    assert " 0/0 " in rows["spent"]
    assert " 0/? " in rows["broken"]
    assert table.splitlines()[-1] == "unrouted: 2 session(s)"


def test_table_marks_the_declared_master_row_with_its_tier():
    from scripts.routing.master_account import MasterAccount

    alpha = balancer.parse_probe("alpha", _stream(0.10, 0.20), 100)
    beta = balancer.parse_probe("beta", _stream(0.10, 0.30), 100)

    table = balancer.render_table(
        [alpha, beta], now=0, marks=balancer.RowMarks(master=MasterAccount("claude", "beta", "max", SUBSCRIPTION))
    )
    rows = {line.split()[1]: line for line in table.splitlines()[2:]}

    assert rows["beta"].split()[1:4] == ["beta", "MASTER", "max"]
    assert "MASTER" not in rows["alpha"]
    assert len(table.splitlines()) == 4


def test_a_tokenless_master_is_an_interactive_row_serving_masters_only():
    from scripts.routing.master_account import MasterAccount

    alpha = balancer.parse_probe("alpha", _stream(0.10, 0.20), 100)
    marks = balancer.RowMarks(master=MasterAccount("claude", "home", "", INTERACTIVE))

    table = balancer.render_table([alpha], now=0, sessions={"home": 1}, marks=marks)
    lines = table.splitlines()

    assert lines[3].split() == ["-", "home", "MASTER", "interactive", "MASTERS", "1/?", "-", "?", *["n/a"] * 5]
    assert "session(s)" not in table
    wide = balancer.render_table([], now=0, include_fable=True, observed={}, sessions={}, marks=marks)
    assert wide.splitlines()[2].split() == [
        "-",
        "home",
        "MASTER",
        "interactive",
        "MASTERS",
        "0/?",
        "-",
        "?",
        *["n/a"] * 7,
        "-",
    ]
    subscription = balancer.RowMarks(master=MasterAccount("claude", "home", "", SUBSCRIPTION))
    assert len(balancer.render_table([alpha], now=0, marks=subscription).splitlines()) == 3


def test_reserve_account_is_chosen_only_when_no_other_has_room(monkeypatch, tmp_path):
    env = _three(monkeypatch)

    assert _pick({**env, "AGENTIHOOKS_RESERVE_ACCOUNTS": "BEST"}, tmp_path).result.account == "LOW"
    assert _pick({**env, "AGENTIHOOKS_RESERVE_ACCOUNTS": "BEST,MID,LOW"}, tmp_path).result.account == "BEST"
    assert _pick({**env, "AGENTIHOOKS_RESERVE_ACCOUNTS": "BEST, LOW"}, tmp_path).result.account == "MID"
    assert _pick(env, tmp_path, {"BEST": 6, "MID": 6, "LOW": 5}).account == "LOW"
    offered = []
    with monkeypatch.context() as patched:
        patched.setattr(balancer.session_bands, "pick", lambda seats: offered.extend(seats))
        with pytest.raises(balancer.RoutingError):
            _pick(env, tmp_path)
    assert {seat.harness for seat in offered} == {"claude"}
    reserved = {**env, "AGENTIHOOKS_RESERVE_ACCOUNTS": "LOW"}
    assert _pick(reserved, tmp_path, {"BEST": 6, "MID": 7}).result.account == "BEST"
    assert _pick(reserved, tmp_path, {"BEST": 6, "MID": 2}).result.account == "MID"


NOW = 1_800_000_000


def _today(account: str, five_left: float, week_left: float, week_hours: float) -> balancer.ProbeResult:
    five = balancer.QuotaWindow(used=100 - five_left, resets_at=NOW + 2 * 3600)
    week = balancer.QuotaWindow(used=100 - week_left, resets_at=NOW + int(week_hours * 3600))
    return balancer.ProbeResult(account, "allowed", "NORMAL", min(five_left, week_left), five, week)


TODAY = [
    _today("ncgma", 75, 93, 159.9),
    _today("nchotma", 95, 8, 34.9),
    _today("ncsmgma", 100, 4, 4.9),
    _today("nctcc", 100, 12, 71.9),
    _today("tccgma", 80, 19, 89.9),
]


def test_todays_accounts_get_band_caps_and_the_next_session_rotates(monkeypatch, tmp_path):
    assert {result.account: balancer.account_cap(result, NOW) for result in TODAY} == {
        "ncgma": session_bands.OPEN,
        "nchotma": session_bands.OPEN,
        "ncsmgma": 0,
        "nctcc": session_bands.OPEN,
        "tccgma": session_bands.OPEN,
    }
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: (TODAY, "live"))
    env = {f"AH_CC_TOKEN_{result.account}": f"tok-{result.account}" for result in TODAY}
    live = {"ncgma": 4, "nchotma": 2, "tccgma": 3}
    order = []
    for _ in range(4):
        decision = balancer.select_credential(env, cache_file=tmp_path / "c.json", sessions=live, now=NOW)
        order.append(decision.result.account)
        live = {**live, decision.result.account: live.get(decision.result.account, 0) + 1}
    assert order == ["nctcc", "nctcc", "nchotma", "nctcc"]


def test_a_reset_window_counts_as_full_and_a_rejected_account_takes_no_session() -> None:
    spent = _today("spent", 2, 3, 4)
    assert balancer.account_cap(spent, NOW) == 0
    assert balancer.account_cap(spent, NOW + 5 * 3600) == session_bands.OPEN
    rejected = balancer.ProbeResult("x", "rejected", "BLOCKED", 0.0, TODAY[0].five_hour, TODAY[0].seven_day)
    assert balancer.account_cap(rejected, NOW) == 0
    assert balancer.account_cap(balancer._error_result("x", "failed"), NOW) is None


def test_the_primary_login_is_capped_to_zero_at_its_reserve(monkeypatch):
    from scripts import master_claude_login as login

    monkeypatch.setenv(login.ORDER_ENV, "main")
    above = balancer.ProbeResult(
        "main", "allowed", "NORMAL", 90.0, balancer.QuotaWindow(4.0), balancer.QuotaWindow(90.0)
    )
    at = balancer.ProbeResult("main", "allowed", "NORMAL", 2.0, balancer.QuotaWindow(4.0), balancer.QuotaWindow(98.0))
    assert balancer.account_cap(above, 1000) == session_bands.OPEN
    assert balancer.account_cap(at, 1000) == 0


def test_a_non_primary_login_at_the_same_usage_is_unaffected(monkeypatch):
    from scripts import master_claude_login as login

    monkeypatch.setenv(login.ORDER_ENV, "main")
    other = balancer.ProbeResult(
        "other", "allowed", "NORMAL", 20.0, balancer.QuotaWindow(4.0), balancer.QuotaWindow(80.0)
    )
    assert balancer.account_cap(other, 1000) == session_bands.OPEN


@pytest.mark.feature("worker-cap-exhaustion")
def test_a_worker_takes_the_host_ceiling_until_its_quota_is_exhausted() -> None:
    full = balancer.ProbeResult("a", "allowed", "NORMAL", 96.0, balancer.QuotaWindow(4.0), balancer.QuotaWindow(2.0))
    assert balancer.account_cap(full, 1000) == session_bands.OPEN
    assert balancer.account_cap(full, 1000, environ={}) == 12
    assert balancer.account_cap(full, 1000, environ={session_bands.HIVE_CEILING_ENV: "0"}) == 0
    spent = balancer.ProbeResult(
        "a", "allowed", "NORMAL", 0.0, balancer.QuotaWindow(4.0), balancer.QuotaWindow(100.0, 2000)
    )
    assert balancer.account_cap(spent, 1000, environ={}) == 0
    exhausted_five = balancer.ProbeResult(
        "a", "allowed", "NORMAL", 96.0, balancer.QuotaWindow(96.0), balancer.QuotaWindow(2.0)
    )
    assert balancer.account_cap(exhausted_five, 1000, environ={}) == 12
    fable = balancer.ProbeResult(
        "a", "allowed", "NORMAL", 96.0, balancer.QuotaWindow(4.0), balancer.QuotaWindow(2.0), balancer.QuotaWindow(50.0)
    )
    assert balancer.account_cap(fable, 1000, include_fable=True, environ={}) == 12
    rejected = balancer.ProbeResult("x", "rejected", "BLOCKED", 0.0, full.five_hour, full.seven_day)
    assert balancer.account_cap(rejected, 1000, environ={}) == 0


def test_fable_routing_caps_on_the_tighter_weekly_window():
    result = balancer.parse_probe("FABLE", _stream(0.20, 0.30, 0.97), 100, include_fable=True)
    assert balancer.account_cap(result, 1000) == session_bands.OPEN
    assert balancer.account_cap(result, 1000, include_fable=True) == 0
    assert balancer.is_routable(result, 1000)
    assert not balancer.is_routable(result, 1000, include_fable=True)
    table = balancer.render_table([result], now=1000, include_fable=True, sessions={})
    assert " 0/0 " in table.splitlines()[2]


def test_an_api_slot_renders_as_its_own_open_row_with_weight_and_cap():
    from scripts.routing.slots import Slot

    result = balancer.ProbeResult("ALPHA", "allowed", "NORMAL", 70, balancer.QuotaWindow(20), balancer.QuotaWindow(30))
    slot = Slot("claude", "api", 3, 1, kind=API, weight=25, provider="gateway")
    table = balancer.render_table([result], now=1000, sessions={"ALPHA": 2, "api": 1}, api=[slot])
    assert table.splitlines() == [
        "#  ACCOUNT        KIND          STATE   SESSIONS  WEIGHT  CAP   ROUTING LEFT  5H LEFT  5H RESET  7D LEFT  7D RESET",
        "-  -------------  ------------  ------  --------  ------  ----  ------------  -------  --------  -------  --------",
        "1  ALPHA          subscription  NORMAL  2/none    -       none  70%           80%      ?         70%      ?       ",
        "-  api (gateway)  api           OPEN    1/3       25%     3     n/a           n/a      n/a       n/a      n/a     ",
    ]
    wide = balancer.render_table([result], now=1000, include_fable=True, observed={"ALPHA": 990}, api=[slot])
    assert wide.splitlines()[3] == (
        "-  api (gateway)  api           OPEN    25%     3    n/a           n/a      n/a       n/a      n/a       "
        "n/a         n/a          -  "
    )


def test_a_week_that_reset_before_now_counts_as_full():
    spent = balancer.ProbeResult(
        "a", "allowed", "NORMAL", 1.0, balancer.QuotaWindow(10.0), balancer.QuotaWindow(99.0, 500)
    )
    assert balancer.account_cap(spent, 1000) == session_bands.OPEN
    assert balancer.account_cap(spent, 400) == 0


def _weighted(monkeypatch, weight, cap=API_UNBOUNDED):
    def policy(harness, environ):
        assert harness == "claude"
        return place.ApiPolicy(weight, cap)

    monkeypatch.setattr(place, "policy", policy)


def test_the_api_share_counts_live_sessions_on_reserved_accounts(monkeypatch, tmp_path):
    env = {**_three(monkeypatch), "ANTHROPIC_API_KEY": "key", "AGENTIHOOKS_RESERVE_ACCOUNTS": "BEST"}
    _weighted(monkeypatch, 25)
    assert _pick(env, tmp_path, {"BEST": 4, "api": 1}).kind == API
    assert _pick(env, tmp_path, {"BEST": 2, "api": 1}).account == "LOW"


def test_an_unreadable_routing_setting_closes_only_the_api_side(monkeypatch, tmp_path, capsys):
    env = {**_three(monkeypatch), "ANTHROPIC_API_KEY": "key"}

    def unreadable(harness, environ):
        raise place.SettingsError("routing settings are unreadable: KeyError")

    monkeypatch.setattr(place, "policy", unreadable)
    nows = _record_closure(monkeypatch)
    assert _pick(env, tmp_path, {"BEST": 1, "MID": 1}).account == "LOW"
    assert capsys.readouterr().err == "[claude] api side closed: routing settings are unreadable: KeyError\n"
    with pytest.raises(balancer.RoutingError) as raised:
        _pick(env, tmp_path, {"BEST": 9, "MID": 9, "LOW": 9}, exclude=["BEST", "MID", "LOW"])
    assert str(raised.value) == (
        "no Claude account has a free session under its quota band outside BEST, LOW, MID; "
        "api side closed: routing settings are unreadable: KeyError"
    )
    assert nows == [1000]


def _record_closure(monkeypatch):
    nows = []
    closure = place.closure

    def record(source, harness, environ, now):
        nows.append(now)
        return closure(source, harness, environ, now)

    monkeypatch.setattr(place, "closure", record)
    return nows


def test_no_tokens_and_an_api_closed_by_settings_name_both_sides(monkeypatch, tmp_path):
    def invalid(harness, environ):
        raise place.SettingsError("routing setting claude-api-weight is invalid")

    monkeypatch.setattr(place, "policy", invalid)
    nows = _record_closure(monkeypatch)
    with pytest.raises(balancer.RoutingError) as raised:
        _pick({"ANTHROPIC_API_KEY": "key"}, tmp_path)
    assert str(raised.value) == (
        "no non-empty AH_CC_TOKEN_* variables found; api side closed: routing setting claude-api-weight is invalid"
    )
    assert nows == [1000]


def test_a_token_named_api_is_reserved_for_the_api_route():
    env = {"AH_CC_TOKEN_api": "x", "AH_CC_TOKEN_": "y", "AH_CC_TOKEN_A": "a", "AH_CC_TOKEN_apix": "b"}
    assert [credential.account for credential in balancer.discover_credentials(env)] == ["A", "apix"]


def test_three_tokens_and_an_api_at_weight_25_give_api_one_of_every_four_sessions(monkeypatch, tmp_path):
    env = {**_three(monkeypatch), "ANTHROPIC_API_KEY": "key"}
    _weighted(monkeypatch, 25)
    sessions, kinds = {}, []
    for _ in range(8):
        decision = _pick(env, tmp_path, dict(sessions))
        kinds.append(decision.kind)
        sessions[decision.account] = sessions.get(decision.account, 0) + 1
    assert kinds == [API, SUBSCRIPTION, SUBSCRIPTION, SUBSCRIPTION] * 2
    assert sessions == {"api": 2, "BEST": 2, "MID": 2, "LOW": 2}


def test_with_every_token_week_below_five_percent_every_session_goes_to_api(monkeypatch, tmp_path):
    spent = [balancer.parse_probe(name, _stream(0.10, 0.97), 100) for name in ("A", "B", "C")]
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: (spent, "cached"))
    env = {"AH_CC_TOKEN_A": "a", "AH_CC_TOKEN_B": "b", "AH_CC_TOKEN_C": "c", "ANTHROPIC_API_KEY": "key"}
    _weighted(monkeypatch, 0)
    for live in range(4):
        decision = _pick(env, tmp_path, {"api": live})
        assert decision == balancer.RouteDecision(None, None, "cached", live, API_UNBOUNDED, kind=API)
        assert decision.account == "api"
    assert balancer.format_selection(decision) == "[agenti] account=api kind=api sessions=3/1000000 source=cached"


def test_an_api_endpoint_alone_routes_without_any_token(monkeypatch, tmp_path):
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: pytest.fail("probed without tokens"))
    _weighted(monkeypatch, 0)
    decision = _pick({"ANTHROPIC_API_KEY": "key"}, tmp_path)
    assert decision == balancer.RouteDecision(None, None, "cached", 0, API_UNBOUNDED, kind=API)


def test_without_an_api_endpoint_no_routing_setting_is_read(monkeypatch, tmp_path):
    env = _three(monkeypatch)
    monkeypatch.setattr(place, "policy", lambda harness, environ: pytest.fail("policy read without an api slot"))
    decision = _pick(env, tmp_path)
    assert (decision.kind, decision.account) == (SUBSCRIPTION, "BEST")
    with pytest.raises(balancer.RoutingError) as raised:
        _pick({}, tmp_path)
    assert str(raised.value) == "no non-empty AH_CC_TOKEN_* variables found"


def test_routing_fails_only_when_the_pool_and_the_api_are_both_closed(monkeypatch, tmp_path):
    env = {**_three(monkeypatch), "ANTHROPIC_API_KEY": "key"}
    full = dict.fromkeys(("BEST", "MID", "LOW"), session_bands.OPEN)
    _weighted(monkeypatch, 0, cap=2)
    assert _pick(env, tmp_path, {**full, "api": 1}).kind == API
    with pytest.raises(balancer.RoutingError) as raised:
        _pick(env, tmp_path, {**full, "api": 2})
    assert str(raised.value) == "no Claude account has a free session under its quota band"
    with pytest.raises(balancer.RoutingError) as raised:
        _pick(env, tmp_path, full, exclude=["api"])
    assert str(raised.value) == "no Claude account has a free session under its quota band outside api"


def test_a_reserved_account_is_used_before_the_api_at_weight_0(monkeypatch, tmp_path):
    env = {**_three(monkeypatch), "ANTHROPIC_API_KEY": "key", "AGENTIHOOKS_RESERVE_ACCOUNTS": "BEST,MID"}
    _weighted(monkeypatch, 0, cap=1)
    assert _pick(env, tmp_path, {"LOW": 4}, exclude=["LOW"]).account == "BEST"
    assert _pick(env, tmp_path, {"LOW": 3}).account == "LOW"


def test_the_launch_time_reaches_the_api_side_and_an_excluded_api_has_no_weight(monkeypatch, tmp_path):
    env = {**_three(monkeypatch), "ANTHROPIC_API_KEY": "key"}
    seen = []

    def api_side(source, harness, environ, now):
        seen.append(now)
        return [], 0

    monkeypatch.setattr(place, "api_side", api_side)
    _pick(env, tmp_path)
    assert seen == [1000]
    assert balancer._api_side(env, {}, {"api"}, 1000) == ([], 0)


def test_an_api_pick_is_never_replaced_by_the_reserve_rule(monkeypatch, tmp_path):
    env = {**_three(monkeypatch), "ANTHROPIC_API_KEY": "key", "AGENTIHOOKS_RESERVE_ACCOUNTS": "api"}
    _weighted(monkeypatch, 100)
    assert _pick(env, tmp_path).kind == API


def test_route_api_resolves_to_the_api_endpoint_and_a_slug_to_its_token():
    env = {"AH_CC_TOKEN_A": "a", "ANTHROPIC_API_KEY": "key"}
    assert balancer.forced(env, "api") == balancer.RouteDecision(None, None, "forced", kind=API)
    assert balancer.forced(env, "A") == balancer.RouteDecision(
        balancer.Credential("AH_CC_TOKEN_A", "a"), None, "forced"
    )
    assert balancer.forced(env, "A").account == "A"
    with pytest.raises(balancer.RoutingError) as raised:
        balancer.forced({"AH_CC_TOKEN_A": "a"}, "api")
    assert str(raised.value) == "account 'api' needs an api endpoint; none is configured"


def test_an_api_launch_carries_no_subscription_token_and_the_route_marker():
    env = {"HOME": "/h", "AH_CC_TOKEN_A": "a", "CLAUDE_CODE_OAUTH_TOKEN": "oauth", "ANTHROPIC_API_KEY": "key"}
    decision = balancer.RouteDecision(None, None, "forced", kind=API)
    assert balancer.launch_environment(decision, env) == {
        "HOME": "/h",
        "ANTHROPIC_API_KEY": "key",
        "AH_ROUTE_API": "1",
        "AGENTIHOOKS_ROUTE_ACCOUNT": "api",
    }


def test_a_token_launch_carries_only_its_own_token_and_no_api_credential():
    env = {"HOME": "/h", "AH_CC_TOKEN_A": "a", "AH_CC_TOKEN_B": "b", "ANTHROPIC_API_KEY": "key", "AH_ROUTE_API": "1"}
    decision = balancer.RouteDecision(balancer.Credential("AH_CC_TOKEN_A", "a"), None, "forced")
    assert balancer.launch_environment(decision, env) == {
        "HOME": "/h",
        "AH_CC_TOKEN_A": "a",
        "CLAUDE_CODE_OAUTH_TOKEN": "a",
        "AGENTIHOOKS_ROUTE_ACCOUNT": "A",
    }


def test_the_operator_takes_the_open_account_with_most_room_when_lane_agents_fill_every_seat(monkeypatch, tmp_path):
    env = _three(monkeypatch)
    full = dict.fromkeys(("BEST", "MID", "LOW"), session_bands.OPEN)
    decision = balancer._overflow_credential(env, cache_file=tmp_path / "c.json", sessions=full, now=1000)
    assert (decision.account, decision.source, decision.sessions, decision.max_sessions) == (
        "BEST",
        "overflow",
        None,
        None,
    )
    assert decision.credential == balancer.Credential("AH_CC_TOKEN_BEST", "b")
    assert decision.result.account == "BEST"


def test_the_operator_takes_a_free_seat_the_normal_way_before_any_overflow(monkeypatch, tmp_path):
    env = _three(monkeypatch)
    decision = balancer._overflow_credential(
        env, cache_file=tmp_path / "c.json", sessions={"BEST": 6, "MID": 6}, now=1000
    )
    assert (decision.account, decision.source) == ("LOW", "cached")


def test_the_operator_overflow_skips_closed_and_excluded_accounts(monkeypatch, tmp_path):
    closed = balancer.parse_probe("CLOSED", _stream(0.10, 0.99), 100)
    best = balancer.parse_probe("BEST", _stream(0.10, 0.20), 100)
    mid = balancer.parse_probe("MID", _stream(0.30, 0.40), 100)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([closed, best, mid], "cached"))
    env = {"AH_CC_TOKEN_CLOSED": "c", "AH_CC_TOKEN_BEST": "b", "AH_CC_TOKEN_MID": "m"}
    full = {"CLOSED": 0, "BEST": 6, "MID": session_bands.OPEN}
    decision = balancer._overflow_credential(
        env, cache_file=tmp_path / "c.json", sessions=full, exclude=["BEST"], now=1000
    )
    assert (decision.account, decision.source) == ("MID", "overflow")
    assert decision.credential == balancer.Credential("AH_CC_TOKEN_MID", "m")


def test_the_operator_overflow_still_fails_when_every_account_is_closed(monkeypatch, tmp_path):
    spent = [balancer.parse_probe(name, _stream(0.10, 0.99), 100) for name in ("A", "B")]
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: (spent, "cached"))
    with pytest.raises(balancer.RoutingError) as raised:
        balancer._overflow_credential(
            {"AH_CC_TOKEN_A": "a", "AH_CC_TOKEN_B": "b"}, cache_file=tmp_path / "c.json", sessions={}, now=1000
        )
    assert str(raised.value) == "no Claude account has a free session under its quota band"


def test_the_operator_overflow_keeps_off_a_reserved_account_while_another_is_open(monkeypatch, tmp_path):
    env = {**_three(monkeypatch), "AGENTIHOOKS_RESERVE_ACCOUNTS": "BEST, MID"}
    full = dict.fromkeys(("BEST", "MID", "LOW"), session_bands.OPEN)
    decision = balancer._overflow_credential(env, cache_file=tmp_path / "c.json", sessions=full, now=1000)
    assert (decision.account, decision.source) == ("LOW", "overflow")
    reserved = {**env, "AGENTIHOOKS_RESERVE_ACCOUNTS": "BEST,MID,LOW"}
    decision = balancer._overflow_credential(reserved, cache_file=tmp_path / "c.json", sessions=full, now=1000)
    assert (decision.account, decision.source) == ("BEST", "overflow")


def test_the_operator_overflow_reads_the_clock_when_no_time_is_given(monkeypatch, tmp_path):
    env = _three(monkeypatch)
    monkeypatch.setattr(balancer.time, "time", lambda: 1000)
    full = dict.fromkeys(("BEST", "MID", "LOW"), session_bands.OPEN)
    decision = balancer._overflow_credential(env, cache_file=tmp_path / "c.json", sessions=full)
    assert (decision.account, decision.source) == ("BEST", "overflow")


def test_the_operator_overflow_honours_the_fable_week_when_asked(monkeypatch, tmp_path):
    spent = balancer.parse_probe("SPENT", _stream(0.10, 0.20, 0.99), 100)
    open_ = balancer.parse_probe("OPEN", _stream(0.30, 0.40, 0.10), 100)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([spent, open_], "cached"))
    env = {"AH_CC_TOKEN_SPENT": "s", "AH_CC_TOKEN_OPEN": "o"}
    decision = balancer._overflow_credential(
        env,
        cache_file=tmp_path / "c.json",
        sessions=dict.fromkeys(("SPENT", "OPEN"), session_bands.OPEN),
        include_fable=True,
        now=1000,
    )
    assert (decision.account, decision.source) == ("OPEN", "overflow")
    assert (
        balancer._overflow_credential(
            env, cache_file=tmp_path / "c.json", sessions=dict.fromkeys(("SPENT", "OPEN"), session_bands.OPEN), now=1000
        ).account
        == "SPENT"
    )


def test_the_operator_overflow_ranks_by_the_fable_week_when_asked(monkeypatch, tmp_path):
    first = balancer.parse_probe("A", _stream(0.10, 0.20, 0.50), 100)
    second = balancer.parse_probe("B", _stream(0.10, 0.20, 0.10), 100)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([first, second], "cached"))
    env = {"AH_CC_TOKEN_A": "a", "AH_CC_TOKEN_B": "b"}
    full = dict.fromkeys(("A", "B"), session_bands.OPEN)
    ranked = balancer._overflow_credential(
        env, cache_file=tmp_path / "c.json", sessions=full, include_fable=True, now=1000
    )
    assert ranked.account == "B"
    assert balancer._overflow_credential(env, cache_file=tmp_path / "c.json", sessions=full, now=1000).account == "A"


@pytest.mark.parametrize("stored", [{"version": 2, "modes": {"normal": {}}}, [1]])
def test_a_cache_of_another_version_or_shape_reads_as_empty(tmp_path: Path, stored: object) -> None:
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps(stored))

    assert balancer._read_cache(cache) == {"version": 1, "modes": {}}


def test_cached_observations_skip_entries_missing_a_result_or_a_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        balancer,
        "probe_credentials",
        lambda credentials, *args, **kwargs: [
            balancer.parse_probe(item.account, _stream(0.20, 0.30), 100) for item in credentials
        ],
    )
    cache = tmp_path / "cache.json"
    alpha = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret-a")
    beta = balancer.Credential("AH_CC_TOKEN_BETA", "secret-b")
    balancer.collect_results([alpha, beta], cache_file=cache, environ={}, now=1000)
    data = json.loads(cache.read_text())
    first, second = data["modes"]["normal"]["accounts"].values()
    first["result"] = None
    del second["observed_at"]
    cache.write_text(json.dumps(data))

    assert balancer.cached_observations(cache_file=cache) == []


def test_requested_model_falls_back_to_empty_when_the_settings_dict_has_no_model(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"other": "value"}))

    assert balancer.requested_model([], settings) == ""


def test_requested_model_falls_back_to_empty_when_the_settings_file_is_not_a_dict(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps([1, 2, 3]))

    assert balancer.requested_model([], settings) == ""


def _model_usage_stream(model: str, model_usage: dict[str, dict[str, int]]) -> str:
    events = [
        {"type": "system", "subtype": "init", "model": model},
        {
            "type": "result",
            "usage": {"input_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
            "modelUsage": model_usage,
        },
    ]
    return "\n".join(json.dumps(event) for event in events)


def test_a_single_model_usage_entry_sets_context_capacity_when_the_model_name_differs() -> None:
    output = _model_usage_stream("claude-haiku-4-5-20251001", {"other-model-name": {"contextWindow": 123456}})

    result = balancer.parse_probe("ALPHA", output, 100)

    assert result.context_capacity == 123456


def test_context_capacity_uses_the_requested_models_own_usage_entry() -> None:
    output = _model_usage_stream(
        "claude-haiku-4-5-20251001",
        {
            "claude-haiku-4-5-20251001": {"contextWindow": 200000},
            "claude-sonnet-4-5-20251001": {"contextWindow": 1000000},
        },
    )

    result = balancer.parse_probe("ALPHA", output, 100)

    assert result.context_capacity == 200000


def test_an_unknown_probe_state_raises_the_fixed_rate_limit_error_text(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "", "")

    def unreachable(*args: object, **kwargs: object) -> None:
        raise claude_usage.Unreachable

    monkeypatch.setattr(claude_usage, "probe", unreachable)
    monkeypatch.setattr(balancer.subprocess, "run", run)
    credential = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")

    result = balancer.probe_credential(credential, "haiku", 10, {})

    assert result.state == "UNKNOWN"
    assert result.error == "rate-limit windows unavailable"


def test_cache_freshness_honours_the_mode_fable_window(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def probe(credentials: list[balancer.Credential], *args: object, **kwargs: object) -> list[balancer.ProbeResult]:
        calls.append([credential.account for credential in credentials])
        return [balancer.parse_probe(item.account, _stream(0.10, 0.10, 0.10), 100) for item in credentials]

    monkeypatch.setattr(balancer, "probe_credentials", probe)
    cache = tmp_path / "cache.json"
    credential = balancer.Credential("AH_CC_TOKEN_ALPHA", "secret")
    stale_fable = balancer.ProbeResult(
        "ALPHA",
        "allowed",
        "NORMAL",
        80.0,
        balancer.QuotaWindow(used=10.0, resets_at=90000),
        balancer.QuotaWindow(used=10.0, resets_at=90000),
        balancer.QuotaWindow(used=10.0, resets_at=500),
    )
    cache.write_text(
        json.dumps(
            {
                "version": 1,
                "modes": {
                    "fable": {
                        "accounts": {
                            "AH_CC_TOKEN_ALPHA": {
                                "observed_at": 1000,
                                "result": balancer._result_data(stale_fable),
                            }
                        }
                    }
                },
            }
        )
    )

    results, source = balancer.collect_results([credential], include_fable=True, cache_file=cache, environ={}, now=1030)

    assert source == "live"
    assert calls == [["ALPHA"]]
    assert results[0].account == "ALPHA"


def test_entry_is_fresh_treats_the_cache_ttl_boundary_as_stale() -> None:
    entry = {
        "observed_at": 940,
        "result": balancer._result_data(balancer.parse_probe("ALPHA", _stream(0.10, 0.10), 100)),
    }

    assert balancer._entry_is_fresh(entry, 1000, False) is False


class _FreshLookingMapping:
    def __init__(self, data: dict[str, object]) -> None:
        self._data = data

    def get(self, key: str) -> object:
        return self._data.get(key)

    def __getitem__(self, key: str) -> object:
        return self._data[key]


def test_entry_is_fresh_rejects_a_non_dict_entry_even_when_it_looks_fresh() -> None:
    result = balancer.parse_probe("ALPHA", _stream(0.10, 0.10), 100)
    entry = _FreshLookingMapping({"observed_at": 999, "result": balancer._result_data(result)})

    assert balancer._entry_is_fresh(entry, 1000, False) is False


@pytest.mark.feature("agenti-operator-launch-overflow")
def test_an_operator_launch_takes_the_account_with_the_fewest_sessions_however_busy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = _three(monkeypatch)
    busy = {"BEST": 6, "MID": 6, "LOW": 4}
    decision = balancer.select_launch_credential(env, cache_file=tmp_path / "c.json", sessions=busy, now=1000)
    assert (decision.account, decision.source) == ("LOW", "cached")
    assert decision.credential == balancer.Credential("AH_CC_TOKEN_LOW", "l")


@pytest.mark.feature("agenti-operator-launch-overflow")
@pytest.mark.parametrize("marker", ["AGENTIHOOKS_SWARM", "AGENTIHOOKS_SLOT_HIVE"])
def test_a_swarm_or_hive_launch_takes_a_busy_account_while_its_quota_lasts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, marker: str
) -> None:
    env = {**_three(monkeypatch), marker: "x"}
    busy = {"BEST": 6, "MID": 6, "LOW": 4}
    decision = balancer.select_launch_credential(env, cache_file=tmp_path / "c.json", sessions=busy, now=1000)
    assert (decision.account, decision.sessions, decision.max_sessions) == ("LOW", 4, session_bands.OPEN)


@pytest.mark.feature("agenti-operator-launch-overflow")
def test_an_operator_launch_takes_a_free_seat_the_normal_way(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = _three(monkeypatch)
    decision = balancer.select_launch_credential(
        env, cache_file=tmp_path / "c.json", sessions={"BEST": 6, "MID": 6}, now=1000
    )
    assert (decision.account, decision.source) == ("LOW", "cached")


@pytest.mark.feature("agenti-operator-launch-overflow")
def test_agenti_outside_a_swarm_launches_on_the_account_with_the_fewest_sessions_when_every_account_is_busy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import install
    from scripts.routing import reservation

    for name, value in _three(monkeypatch).items():
        monkeypatch.setenv(name, value)
    for name in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_SLOT_HIVE", "AGENTIHOOKS_SLOT_EXECUTION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr("scripts.deps_preflight.ensure", lambda: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/opt/claude")
    monkeypatch.setattr(balancer, "route_requires_fable", lambda *args: False)
    monkeypatch.setattr(reservation, "slot_gate", lambda harness, environ: reservation.SlotGate(harness, frozenset()))
    monkeypatch.setattr("hooks.context.account_sessions.sessions_by_account", lambda: {"BEST": 6, "MID": 6, "LOW": 5})
    launched: dict[str, str] = {}

    def execvpe(binary: str, argv: list[str], env: dict[str, str]) -> None:
        launched.update(binary=binary, token=env["CLAUDE_CODE_OAUTH_TOKEN"])
        raise RuntimeError("exec reached")

    monkeypatch.setattr(install.os, "execvpe", execvpe)
    with pytest.raises(RuntimeError, match="^exec reached$"):
        install.cmd_claude([])
    assert launched == {"binary": "/opt/claude", "token": "l"}
    assert capsys.readouterr().out == (
        f"[agenti] account=LOW routing_left=30% 5h_left=50% 7d_left=30% sessions=5/{session_bands.OPEN} source=cached\n"
    )


@pytest.mark.feature("agenti-operator-launch-overflow")
def test_an_operator_launch_skips_an_account_under_five_percent_of_its_five_hour_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mid = balancer.parse_probe("MID", _stream(0.30, 0.40), 100)
    low = balancer.parse_probe("LOW", _stream(0.50, 0.70), 100)
    env = {"AH_CC_TOKEN_TIRED": "t", "AH_CC_TOKEN_MID": "m", "AH_CC_TOKEN_LOW": "l"}
    busy = {"TIRED": 0, "MID": 6, "LOW": 4}
    for five, week, picked in ((0.97, 0.05, "TIRED"), (0.05, 0.97, "LOW")):
        tired = balancer.parse_probe("TIRED", _stream(five, week), 100)
        results = ([tired, mid, low], "cached")
        monkeypatch.setattr(balancer, "collect_results", lambda *args, results=results, **kwargs: results)
        decision = balancer.select_launch_credential(env, cache_file=tmp_path / "c.json", sessions=busy, now=1000)
        assert (decision.account, decision.source) == (picked, "cached")


@pytest.mark.feature("agenti-operator-launch-overflow")
@pytest.mark.parametrize("now", [1000, None])
def test_an_operator_launch_names_each_account_s_real_refusal_when_every_account_is_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, now: float | None
) -> None:
    monkeypatch.setattr(balancer.time, "time", lambda: 1000.0)
    weak = balancer.parse_probe("WEAK", _stream(0.10, 0.96), 100)
    spent = balancer.parse_probe("SPENT", _stream(0.10, 0.99), 100)
    skipped = balancer.parse_probe("SKIPPED", _stream(0.10, 0.10), 100)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([weak, spent, skipped], "cached"))
    env = {"AH_CC_TOKEN_WEAK": "t", "AH_CC_TOKEN_SPENT": "s", "AH_CC_TOKEN_SKIPPED": "k"}
    with pytest.raises(balancer.RoutingError) as raised:
        balancer.select_launch_credential(
            env, cache_file=tmp_path / "c.json", sessions={}, exclude=["SKIPPED"], now=now
        )
    assert str(raised.value) == (
        "no Claude account is open: WEAK: 4% of its week left, under the 5% floor; "
        "SPENT: 1% of its week left, under the 5% floor; SKIPPED: excluded from this launch"
    )
    assert [result.account for result in raised.value.results] == ["WEAK", "SPENT", "SKIPPED"]


@pytest.mark.feature("agenti-operator-launch-overflow")
@pytest.mark.parametrize(
    ("marker", "selector"),
    [
        ("", "_overflow_credential"),
        ("AGENTIHOOKS_SWARM", "select_credential"),
        ("AGENTIHOOKS_SLOT_HIVE", "select_credential"),
    ],
)
def test_the_launch_selector_forwards_every_option_to_the_selector_it_picks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, marker: str, selector: str
) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    for name in ("_overflow_credential", "select_credential"):
        monkeypatch.setattr(balancer, name, lambda environ, _name=name, **kwargs: calls.append((_name, kwargs)))
    env = {marker: "x"} if marker else {}
    balancer.select_launch_credential(env)
    balancer.select_launch_credential(
        env,
        include_fable=True,
        claude_bin="/opt/claude",
        sessions={"A": 1},
        exclude=["B"],
        cache_file=tmp_path / "c.json",
        now=5.0,
    )
    defaults = {
        "include_fable": False,
        "claude_bin": "claude",
        "sessions": None,
        "exclude": (),
        "cache_file": None,
        "now": None,
    }
    given = {
        "include_fable": True,
        "claude_bin": "/opt/claude",
        "sessions": {"A": 1},
        "exclude": ["B"],
        "cache_file": tmp_path / "c.json",
        "now": 5.0,
    }
    assert calls == [(selector, defaults), (selector, given)]


@pytest.mark.feature("quick-swarm")
@pytest.mark.parametrize(
    ("marker", "selector"), [("", "_overflow_credential"), ("AGENTIHOOKS_SWARM", "select_credential")]
)
def test_a_launch_routes_over_the_operator_token_block_its_shell_never_loaded(
    monkeypatch: pytest.MonkeyPatch, marker: str, selector: str
) -> None:
    seen: dict[str, str] = {}

    def selected(environ: dict[str, str], **kwargs: object) -> None:
        seen.update({name: value for name, value in environ.items() if name.startswith(balancer.TOKEN_PREFIX)})
        raise balancer.RoutingError("stop")

    block = {"AH_CC_TOKEN_alpha": "block-token", "AH_CC_TOKEN_beta": "block-beta"}
    monkeypatch.setattr(balancer.operator_env, "block_tokens", lambda: dict(block))
    monkeypatch.setattr(balancer, selector, selected)
    held = {"HOME": "/home/operator", "AH_CC_TOKEN_beta": "caller-beta", **({marker: "x"} if marker else {})}
    with pytest.raises(balancer.RoutingError, match="^stop$"):
        balancer.select_launch_credential(held)
    assert seen == {"AH_CC_TOKEN_alpha": "block-token", "AH_CC_TOKEN_beta": "block-beta"}
    filled = dict(held)
    monkeypatch.setattr(balancer.operator_env, "values", lambda environ: {})
    balancer.operator_env.fill(filled)
    assert {name: value for name, value in filled.items() if name.startswith(balancer.TOKEN_PREFIX)} == seen


def _window_result(
    account: str,
    five: float | None,
    week: float | None,
    *,
    status: str = "allowed",
    fable: float | None = None,
    week_resets: int = 91000,
    five_resets: int = 4600,
) -> balancer.ProbeResult:
    return balancer.ProbeResult(
        account,
        status,
        "NORMAL",
        None,
        balancer.QuotaWindow(five, five_resets),
        balancer.QuotaWindow(week, week_resets),
        balancer.QuotaWindow(fable, 91000),
    )


@pytest.mark.feature("agenti-operator-launch-overflow")
@pytest.mark.parametrize(
    ("result", "include_fable", "reason"),
    [
        (_window_result("SKIPPED", 10, 10), False, "excluded from this launch"),
        (_window_result("A", 10, 10, status="rejected"), False, "the provider revoked or rejects this token"),
        (_window_result("A", 10, 10, status="revoked"), False, "the provider revoked or rejects this token"),
        (_window_result("A", 10, None), False, "no fresh quota reading"),
        (_window_result("A", 10, 10), True, "no fresh quota reading"),
        (_window_result("A", 10, 10, fable=97), True, "3% of its week left, under the 5% floor"),
        (_window_result("A", 10, 96), False, "4% of its week left, under the 5% floor"),
        (_window_result("A", 10, 95), False, "open"),
        (_window_result("A", 10, 99, week_resets=500), False, "open"),
        pytest.param(
            _window_result("A", 96, 10),
            False,
            "open",
            id="result9-False-4% of its five hour window left, under the 5% floor",
        ),
        (_window_result("A", 95, 10), False, "open"),
        (_window_result("A", None, 10), False, "open"),
        (_window_result("A", 99, 10, five_resets=500), False, "open"),
        (_window_result("PRIMARY", 10, 85), False, "the primary login keeps its week reserve"),
    ],
)
def test_the_launch_refusal_names_the_rule_that_closes_the_account(
    monkeypatch: pytest.MonkeyPatch, result: balancer.ProbeResult, include_fable: bool, reason: str
) -> None:
    from scripts.routing import reservation

    seen: list[tuple[str, float, bool]] = []

    def primary_reserved(slug: str, week: float, environ: object) -> bool:
        seen.append((slug, week, environ is balancer.os.environ))
        return slug == "PRIMARY"

    monkeypatch.setattr(reservation, "primary_reserved", primary_reserved)
    assert balancer._launch_refusal(result, 1000, include_fable, {"SKIPPED"}) == reason
    if result.account == "PRIMARY":
        assert seen == [("PRIMARY", 15.0, True)]


@pytest.mark.feature("agenti-operator-launch-overflow")
def test_an_operator_launch_keeps_a_refusal_that_read_no_account(monkeypatch: pytest.MonkeyPatch) -> None:
    refusal = balancer.RoutingError("no non-empty AH_CC_TOKEN_* variables found")

    def refuse(environ: object, **kwargs: object) -> None:
        raise refusal

    monkeypatch.setattr(balancer, "_overflow_credential", refuse)
    with pytest.raises(balancer.RoutingError) as raised:
        balancer.select_launch_credential({})
    assert raised.value is refusal


@pytest.mark.feature("agenti-operator-launch-overflow")
def test_an_operator_launch_names_the_fable_week_when_it_closes_the_only_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fable = balancer.parse_probe("FABLE", _stream(0.10, 0.10, 0.97), 100)
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([fable], "cached"))
    with pytest.raises(balancer.RoutingError) as raised:
        balancer.select_launch_credential(
            {"AH_CC_TOKEN_FABLE": "f"}, include_fable=True, cache_file=tmp_path / "c.json", sessions={}, now=1000
        )
    assert str(raised.value) == "no Claude account is open: FABLE: 3% of its week left, under the 5% floor"
