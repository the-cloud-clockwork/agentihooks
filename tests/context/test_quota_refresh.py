"""A session hears once that its quota was refreshed, and a repainted old reading never counts as a new one."""

import json
import os
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks import common, config, hook_manager
from hooks.context import quota_policy, quota_refresh, quota_usage

pytestmark = pytest.mark.unit
RESET = 4_000_000_000
SID = "refresh-session"


class Clock:
    now = 1_800_000_000.0


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Clock:
    for name in tuple(os.environ):
        if name.startswith(("AH_CC_TOKEN_", "AH_ROUTE_", "AGENTIHOOKS_ROUTE", "AGENTIHOOKS_SWARM")):
            monkeypatch.delenv(name)
    monkeypatch.delenv("AGENTIHOOKS_TARGET", raising=False)
    monkeypatch.setattr(quota_usage, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(quota_usage, "QUOTA_USAGE_STALE_SEC", 300)
    monkeypatch.setattr(config, "QUOTA_POLICY_ENABLED", True)
    held = Clock()
    monkeypatch.setattr(time, "time", lambda: held.now)
    return held


def answered(clock: Clock, used: float, api_ms: float, session: str = SID, after: float = 60) -> None:
    clock.now += after
    painted(used, api_ms, session)


def painted(used: float, api_ms: float, session: str = SID) -> None:
    quota_usage.record_rate_limits(session, {"seven_day": {"used_percentage": used, "resets_at": RESET}}, api_ms=api_ms)


def probed(tmp_path: Path, at: float, used: float, mode: str = "normal", **result: Any) -> None:
    window = {"used": used, "resets_at": RESET}
    entry = {"observed_at": at, "result": {"provider_status": "allowed", "seven_day": window, **result}}
    cache = {"version": 1, "modes": {mode: {"accounts": {"AH_CC_TOKEN_one": entry}}}}
    (tmp_path / "claude-router-cache.json").write_text(json.dumps(cache), encoding="utf-8")


@pytest.mark.feature("quota-refreshed-notice")
def test_a_refresh_by_hand_with_the_same_reset_date_is_told_once(clock: Clock) -> None:
    answered(clock, 92, 100)
    assert quota_refresh.notice(SID) is None
    answered(clock, 8, 200)
    told = quota_refresh.notice(SID)
    assert told is not None
    assert told.startswith("QUOTA REFRESHED — this login now has 92% of its 7-day quota left.")
    assert "Every earlier quota warning or percentage in this conversation is out of date" in told
    assert quota_refresh.notice(SID) is None
    answered(clock, 9, 300)
    assert quota_refresh.notice(SID) is None


@pytest.mark.feature("quota-refreshed-notice")
def test_the_next_refresh_is_told_again(clock: Clock) -> None:
    for number, used in enumerate((92, 8, 91, 3)):
        answered(clock, used, number)
        assert (quota_refresh.notice(SID) is not None) is (used < 10)


@pytest.mark.feature("quota-refreshed-notice")
def test_a_small_drop_and_a_session_without_a_reading_say_nothing(clock: Clock) -> None:
    assert quota_refresh.notice(SID) is None
    assert quota_refresh.notice("") is None
    answered(clock, 92, 1)
    assert quota_refresh.notice(SID) is None
    answered(clock, 82.5, 2)
    assert quota_refresh.notice(SID) is None
    answered(clock, 82, 3)
    assert quota_refresh.notice(SID) is not None


@pytest.mark.feature("quota-refreshed-notice")
def test_an_idle_status_line_never_makes_an_old_reading_new(clock: Clock, tmp_path: Path) -> None:
    answered(clock, 57, 100)
    measured = clock.now
    clock.now += 200
    painted(57, 100)
    path = tmp_path / "quota_usage" / f"{SID}.json"
    assert json.loads(path.read_text())["updated_at"] == measured
    clock.now += 101
    painted(57, 100)
    assert quota_usage.quota_banner(SID) is None
    answered(clock, 57, 101, after=0)
    assert json.loads(path.read_text())["updated_at"] == clock.now


@pytest.mark.feature("quota-refreshed-notice")
def test_a_reading_stored_before_the_model_time_keeps_its_time_while_it_repaints(clock: Clock, tmp_path: Path) -> None:
    window = {"seven_day": {"used_percentage": 57, "resets_at": RESET}}
    quota_usage.record_rate_limits(SID, window)
    stored = clock.now
    clock.now += 50
    painted(57, 100)
    saved = json.loads((tmp_path / "quota_usage" / f"{SID}.json").read_text())
    assert (saved["updated_at"], saved["api_ms"]) == (stored, 100)


@pytest.mark.feature("quota-refreshed-notice")
def test_a_newer_probe_of_the_same_account_replaces_the_old_reading_at_the_first_prompt(
    clock: Clock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AH_CC_TOKEN_one", "t")
    answered(clock, 97, 1)
    assert quota_refresh.notice(SID) is None
    clock.now += 100
    probed(tmp_path, clock.now, 5)
    told = quota_refresh.notice(SID)
    assert told is not None and "account one now has 95% of its 7-day quota left" in told
    windows = quota_policy._session_windows(SID)
    assert windows is not None and windows[1] == 5
    probed(tmp_path, clock.now - 200, 97)
    assert quota_refresh.notice(SID) is None


@pytest.mark.feature("quota-refreshed-notice")
def test_a_probe_of_another_account_never_replaces_the_session_reading(
    clock: Clock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AH_CC_TOKEN_one", "t")
    monkeypatch.setenv("AGENTIHOOKS_ROUTE_ACCOUNT", "two")
    answered(clock, 97, 1)
    probed(tmp_path, clock.now + 1, 5)
    assert quota_refresh.notice(SID) is None
    reading = quota_usage.live_reading(SID)
    assert reading is not None and reading[1] == "two"


@pytest.mark.feature("quota-refreshed-notice")
def test_a_session_resumed_on_another_account_hears_of_the_move_and_not_of_a_refresh(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_ROUTE_ACCOUNT", "one")
    answered(clock, 97, 1)
    assert quota_refresh.notice(SID) is None
    monkeypatch.setenv("AGENTIHOOKS_ROUTE_ACCOUNT", "two")
    answered(clock, 20, 2)
    told = quota_refresh.notice(SID)
    assert told is not None
    assert told.startswith("QUOTA CHANGED — this session now runs on account two, which has 80% of its 7-day quota")
    answered(clock, 3, 3)
    told = quota_refresh.notice(SID)
    assert told is not None and told.startswith("QUOTA REFRESHED — account two now has 97%")


@pytest.mark.feature("quota-refreshed-notice")
def test_the_record_outlives_the_session_end_and_goes_after_a_month(clock: Clock, tmp_path: Path) -> None:
    answered(clock, 97, 1)
    assert quota_refresh.notice(SID) is None
    seen = tmp_path / "quota_policy" / f"{SID}.seen"
    os.utime(seen, (clock.now, clock.now))
    quota_policy.clear_session_state(SID)
    quota_usage.clear_session_state(SID)
    answered(clock, 4, 1)
    assert quota_refresh.notice(SID) is not None
    os.utime(seen, (clock.now, clock.now))
    clock.now += quota_refresh.KEEP_S + 1
    quota_policy.clear_session_state("another")
    assert not seen.exists()


@pytest.mark.feature("quota-refreshed-notice")
def test_a_broken_record_starts_again(clock: Clock, tmp_path: Path) -> None:
    seen = tmp_path / "quota_policy" / f"{SID}.seen"
    seen.parent.mkdir(parents=True)
    for text in ("{", "[]", ""):
        seen.write_text(text, encoding="utf-8")
        answered(clock, 97, clock.now)
        assert quota_refresh.notice(SID) is None
        assert json.loads(seen.read_text())["used"] == {"seven_day": 97.0}


@pytest.mark.feature("quota-refreshed-notice")
def test_the_box_shows_with_the_week_alone(clock: Clock) -> None:
    answered(clock, 72, 1)
    banner = quota_usage.quota_banner(SID)
    assert banner is not None and "7D REMAINING: 28%" in banner
    assert "5H REMAINING" not in banner


@pytest.mark.feature("quota-refreshed-notice")
@pytest.mark.parametrize("agent_id", ["", "sub-1"])
def test_the_tool_and_prompt_hooks_tell_the_main_conversation_only(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, agent_id: str
) -> None:
    answered(clock, 97, 1)
    assert hook_manager._quota_refresh_blocks(SID) == []
    answered(clock, 4, 2)
    blocks = hook_manager._quota_refresh_blocks(SID, agent_id)
    assert [kind for kind, _ in blocks] == ([] if agent_id else ["alert"])
    injected = Mock()
    monkeypatch.setattr(common, "inject_context", injected)
    hook_manager._inject_quota_refresh(SID)
    assert injected.call_count == (1 if agent_id else 0)


@pytest.mark.feature("quota-refreshed-notice")
def test_the_policy_switch_silences_it_and_an_unwritable_folder_is_logged(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    logged = Mock()
    monkeypatch.setattr(hook_manager, "log", logged)
    monkeypatch.setattr(quota_refresh, "notice", Mock(side_effect=OSError("read only")))
    assert hook_manager._quota_refresh_blocks(SID) == []
    logged.assert_called_once_with("quota refresh notice failed", {"session_id": SID, "error": "read only"})
    monkeypatch.setattr(config, "QUOTA_POLICY_ENABLED", False)
    assert hook_manager._quota_refresh_blocks(SID) == []
    logged.assert_called_once()


@pytest.mark.feature("quota-refreshed-notice")
def test_a_codex_session_hears_it_and_its_early_warning_is_armed_again(
    clock: Clock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import account_sessions
    from scripts import codex_quota

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "alpha")
    window = codex_quota.QuotaWindow
    reading = {"used": 93.0}
    monkeypatch.setattr(
        codex_quota,
        "session_quota",
        lambda environ, session: codex_quota.CodexQuota(
            observed_at=clock.now, plan_type="plus", seven_day=window(used=reading["used"], resets_at=RESET)
        ),
    )
    warned = tmp_path / "quota_policy" / "warned" / "codex-alpha-7-day"
    warned.parent.mkdir(parents=True)
    warned.write_text(str(RESET), encoding="utf-8")
    assert quota_refresh.notice(SID) is None
    assert warned.exists()
    clock.now += 60
    reading["used"] = 2.0
    told = quota_refresh.notice(SID)
    assert told is not None and "account alpha now has 98% of its 7-day quota left" in told
    assert not warned.exists()


@pytest.fixture
def refused(clock: Clock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("AH_CC_TOKEN_one", "t")
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(clock.now))
    event = {
        "type": "assistant",
        "timestamp": stamp,
        "isApiErrorMessage": True,
        "apiErrorStatus": 429,
        "apiErrorParams": {"limit_kind": "model", "limit_model": "Fable"},
        "quotaLimits": {"resetsAt": RESET},
        "message": {"content": []},
    }
    transcript = tmp_path / "refused.jsonl"
    transcript.write_text(json.dumps(event) + "\n", encoding="utf-8")
    return {"session_id": SID, "transcript_path": str(transcript)}


@pytest.mark.feature("quota-refreshed-notice")
@pytest.mark.parametrize(
    ("after", "status", "used", "lifted"),
    [(60, "allowed", 2, True), (-60, "allowed", 2, False), (60, "rejected", 2, False), (60, "allowed", 100, False)],
)
def test_a_later_probe_with_room_lifts_the_fable_block(
    refused: dict[str, Any], clock: Clock, tmp_path: Path, after: float, status: str, used: float, lifted: bool
) -> None:
    probed(tmp_path, clock.now + after, 5, "fable", provider_status=status, fable={"used": used, "resets_at": RESET})
    assert (quota_usage.model_limit_block(refused, dict(os.environ)) is None) is lifted


@pytest.mark.feature("quota-refreshed-notice")
def test_the_fable_block_lets_one_prompt_measure_again_after_a_quarter_hour(
    refused: dict[str, Any], clock: Clock
) -> None:
    clock.now += quota_usage.FABLE_RETRY_S - 1
    with pytest.raises(hook_manager.BlockAction, match="Fable week exhausted"):
        quota_usage.guard_model_limit(refused)
    clock.now += 1
    quota_usage.guard_model_limit(refused)
