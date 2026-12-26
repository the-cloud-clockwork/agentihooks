import json
from pathlib import Path
from typing import Any

import pytest

from hooks.context import quota_refresh, quota_usage
from scripts import claude_login, master_claude_login, master_logins
from scripts import claude_quota_balancer as quota


@pytest.fixture
def refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    monkeypatch.setattr(quota_usage, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(quota_usage.time, "time", lambda: 2000.0)
    messages: list[str] = []
    monkeypatch.setattr(
        "scripts.inbox.store.connect",
        lambda *args: type("Inbox", (), {"send": lambda self, *args, **kw: messages.append(args[2])})(),
    )
    env = {
        "AGENTIHOOKS_HOME": str(tmp_path),
        "AH_CC_TOKEN_fixture": "fixture",
        "AGENTIHOOKS_SWARM": "fixture",
        "AGENTIHOOKS_AGENT_NAME": "worker",
    }
    transcript = tmp_path / "session.jsonl"
    event = {
        "type": "assistant",
        "isApiErrorMessage": True,
        "apiErrorStatus": 429,
        "apiErrorParams": {"limit_kind": "model", "limit_model": "Fable"},
        "quotaLimits": {"status": "rejected", "rateLimitType": "seven_day_overage_included", "resetsAt": 5000},
        "uuid": "refusal",
        "message": {"model": "<synthetic>", "content": []},
    }
    transcript.write_text(json.dumps(event) + "\n")
    return {"session_id": "session", "transcript_path": str(transcript)}, env, messages


@pytest.mark.feature("fable-runtime-observations")
def test_refusal_is_cached_reported_once_and_blocks_repeated_requests(
    refusal: tuple[dict[str, Any], dict[str, str], list[str]],
) -> None:
    payload, env, messages = refusal
    quota_usage.record_rate_limits("session", {"seven_day": {"used_percentage": 20, "resets_at": 6000}}, env)
    first = quota_usage.model_limit_block(payload, env)
    assert first and "Fable" in first and "reset" in first
    assert quota_usage.model_limit_block(payload, env) == first
    assert len(messages) == 1 and "fixture" in messages[0] and "Fable" in messages[0]
    reading = quota.cached_observations(include_fable=True, environ=env)[0][1]
    assert reading.fable.used == 100 and reading.fable.resets_at == 5000
    assert reading.seven_day.used == 20
    assert quota.model_eligibility("fixture", "fable", env, now=2000)[0] is False
    assert quota.model_eligibility("fixture", "opus", env, now=2000)[0] is True


@pytest.mark.feature("quota-message-keeps-its-record")
def test_a_live_probe_lifts_the_stored_refusal_and_a_second_refusal_with_the_same_reset_is_stored_again(
    refusal: tuple[dict[str, Any], dict[str, str], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    payload, env, messages = refusal
    transcript = Path(payload["transcript_path"])
    event = json.loads(transcript.read_text())

    def refused_at(second: int) -> None:
        stamp = f"1970-01-01T00:{second // 60:02d}:{second % 60:02d}.000Z"
        transcript.write_text(json.dumps({**event, "timestamp": stamp}) + "\n")

    refused_at(1900)
    assert quota_usage.model_limit_block(payload, env)
    week, fable = quota.QuotaWindow(5, 5000), quota.QuotaWindow(2, 5000)
    room = quota.ProbeResult("fixture", "allowed", "OPEN", 95, quota.QuotaWindow(), week, fable, model="fable")
    monkeypatch.setattr(quota, "probe_credentials", lambda *args: [room])
    credential = quota.Credential("AH_CC_TOKEN_fixture", "fixture")
    quota.collect_results([credential], include_fable=True, refresh=True, environ=env, now=2000)
    assert quota.model_eligibility("fixture", "fable", env, now=2000)[0] is True
    assert quota_usage.model_limit_block(payload, env) is None
    refused_at(2100)
    monkeypatch.setattr(quota_usage.time, "time", lambda: 2200.0)
    assert quota_usage.model_limit_block(payload, env)
    assert len(messages) == 2
    assert quota.model_eligibility("fixture", "fable", env, now=2200)[0] is False


@pytest.mark.feature("fable-runtime-observations")
def test_a_long_transcript_and_an_unset_model_marker_warn_about_nothing_and_a_broken_line_does(
    refusal: tuple[dict[str, Any], dict[str, str], list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    payload, env, _ = refusal
    transcript = Path(payload["transcript_path"])
    event = transcript.read_text()
    transcript.write_text(json.dumps({"type": "user", "text": "x" * 300000}) + "\n" + event)
    blocked = quota_usage.model_limit_block(payload, env)
    assert blocked and "Fable" in blocked
    loggers = (quota_usage.__name__, quota_refresh.__name__)
    assert [record for record in caplog.records if record.name in loggers] == []
    transcript.write_text("{broken\n" + event)
    assert quota_usage.model_limit_block(payload, env) == blocked
    logged = [record.getMessage() for record in caplog.records if record.name in loggers]
    assert [message.split(":")[1] for message in logged] == [" malformed transcript line"]


@pytest.mark.feature("fable-runtime-observations")
def test_a_changed_model_or_elapsed_reset_allows_work(
    refusal: tuple[dict[str, Any], dict[str, str], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    payload, env, messages = refusal
    marker = tmp_path / "context_usage" / "session.model"
    marker.parent.mkdir()
    marker.write_text(json.dumps(["fixture", "worker", "claude-opus-4-6", "high"]))
    assert quota_usage.model_limit_block(payload, env) is None
    marker.unlink()
    monkeypatch.setattr(quota_usage.time, "time", lambda: 5001.0)
    assert quota_usage.model_limit_block(payload, env) is None


@pytest.mark.feature("fable-runtime-observations")
def test_standalone_model_switch_releases_the_refusal_without_swarm_reports(
    refusal: tuple[dict[str, Any], dict[str, str], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from hooks import config, statusline

    payload, env, messages = refusal
    env = {key: value for key, value in env.items() if key not in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME")}
    for key in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    reports: list[str] = []
    monkeypatch.setattr("hooks.context.swarm_heartbeat.report", lambda *args: reports.append("unexpected"))
    statusline._report_session_model("session", "claude-opus-4-6", "high")
    assert quota_usage.model_limit_block(payload, env) is None
    marker = tmp_path / "context_usage" / "session.model"
    changed = marker.stat().st_mtime_ns
    statusline._report_session_model("session", "claude-opus-4-6", "high")
    assert marker.stat().st_mtime_ns == changed
    assert reports == messages == []


@pytest.mark.feature("fable-runtime-observations")
@pytest.mark.parametrize(
    "event",
    [
        {"type": "assistant", "message": {"content": [{"text": "You've hit your Fable limit"}]}},
        {
            "type": "assistant",
            "isApiErrorMessage": True,
            "apiErrorStatus": 429,
            "apiErrorParams": {"limit_kind": "account", "limit_model": "Fable"},
        },
    ],
)
def test_quoted_or_general_errors_do_not_become_model_refusals(
    refusal: tuple[dict[str, Any], dict[str, str], list[str]],
    event: dict[str, Any],
) -> None:
    payload, env, messages = refusal
    Path(payload["transcript_path"]).write_text(json.dumps(event) + "\n")
    assert quota_usage.model_limit_block(payload, env) is None
    assert messages == []


@pytest.mark.feature("fable-runtime-observations")
def test_native_snapshot_retains_fable_and_token_account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota_usage, "AGENTIHOOKS_HOME", tmp_path)
    quota_usage.record_rate_limits(
        "session",
        {"seven_day_overage_included": {"used_percentage": 100, "resets_at": 5000}},
        {"AH_CC_TOKEN_fixture": "fixture"},
    )
    snapshot = quota_usage.latest_snapshot("fixture")
    assert snapshot is not None
    assert snapshot[1]["seven_day_overage_included"]["used_percentage"] == 100


@pytest.mark.feature("fable-runtime-observations")
def test_prompt_hook_blocks_before_another_provider_request(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import hook_manager

    monkeypatch.setattr(
        quota_usage, "model_limit_block", lambda payload, *args: "Fable exhausted; reset 5000", raising=False
    )
    monkeypatch.setattr(hook_manager, "_prompt_steps", lambda *args: None)
    with pytest.raises(hook_manager.BlockAction, match="Fable exhausted"):
        hook_manager.on_user_prompt_submit({"session_id": "session"})


@pytest.mark.feature("fable-runtime-observations")
@pytest.mark.parametrize(
    ("age", "used", "expected"), [(10, 100, "0% left"), (1000, 20, "unknown"), (0, None, "unknown")]
)
def test_slot_listing_shows_fable_reset_and_reading_age(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    age: int,
    used: float | None,
    expected: str,
) -> None:
    monkeypatch.setattr(master_claude_login, "logins", lambda: {1: "fixture"})
    monkeypatch.setattr(master_claude_login, "holders", lambda path: [])
    monkeypatch.setattr(master_logins, "usage", lambda *args: (0, 20, 2000))
    result = quota.ProbeResult(
        "fixture",
        "allowed",
        "NORMAL",
        80,
        quota.QuotaWindow(),
        quota.QuotaWindow(20, 6000),
        quota.QuotaWindow(used, 5000),
    )
    monkeypatch.setattr(quota, "cached_observations", lambda **kwargs: [(2000 - age, result)])
    monkeypatch.setattr(quota_usage.time, "time", lambda: 2000.0)
    assert claude_login.listing() == 0
    text = capsys.readouterr().out
    assert "Fable" in text and expected in text
    assert "reset" in text and "age" in text
