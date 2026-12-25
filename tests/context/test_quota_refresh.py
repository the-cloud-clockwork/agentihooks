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
    monkeypatch.setattr(quota_policy, "AGENTIHOOKS_HOME", tmp_path)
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


def warned(clock: Clock, used: float, level: float = 90) -> None:
    quota_refresh.told(SID, {"seven_day": (used, level)}, clock.now)


def probed(tmp_path: Path, at: float, used: float, mode: str = "normal", **result: Any) -> None:
    window = {"used": used, "resets_at": RESET}
    entry = {"observed_at": at, "result": {"provider_status": "allowed", "seven_day": window, **result}}
    cache = {"version": 1, "modes": {mode: {"accounts": {"AH_CC_TOKEN_one": entry}}}}
    (tmp_path / "claude-router-cache.json").write_text(json.dumps(cache), encoding="utf-8")


@pytest.mark.feature("quota-refreshed-notice")
def test_a_refresh_by_hand_with_the_same_reset_date_is_told_once(clock: Clock) -> None:
    answered(clock, 92, 100)
    warned(clock, 92)
    assert quota_refresh.notice(SID) is None
    answered(clock, 8, 200)
    assert quota_refresh.notice(SID) == (
        "QUOTA REFRESHED: this login now has 92% of its 7-day quota left. "
        "Ignore every earlier quota warning. A handoff ordered for quota and not yet given is withdrawn."
    )
    assert quota_refresh.notice(SID) is None
    answered(clock, 7, 300)
    assert quota_refresh.notice(SID) is None


@pytest.mark.feature("quota-refreshed-notice")
def test_the_next_refresh_is_told_again(clock: Clock) -> None:
    for number, used in enumerate((92, 8, 91, 3)):
        answered(clock, used, number)
        if used > 90:
            warned(clock, used)
        assert (quota_refresh.notice(SID) is not None) is (used < 10)


@pytest.mark.feature("quota-message-keeps-its-record")
@pytest.mark.parametrize(
    ("used", "level", "now", "told"),
    [(92, 90, 91, False), (100, 90, 90, False), (92, 90, 84, True), (90, 90, 89, True), (31, 30, 29, True)],
)
def test_only_a_reading_below_the_warned_percent_and_the_level_is_a_refresh(
    clock: Clock, used: float, level: float, now: float, told: bool
) -> None:
    warned(clock, used, level)
    answered(clock, now, 1)
    assert (quota_refresh.notice(SID) is not None) is told


@pytest.mark.feature("quota-message-keeps-its-record")
def test_a_session_that_got_no_quota_message_hears_of_no_refresh(clock: Clock) -> None:
    assert quota_refresh.notice("") is None
    answered(clock, 97, 1)
    assert quota_refresh.notice(SID) is None
    answered(clock, 3, 2)
    assert quota_refresh.notice(SID) is None
    quota_refresh.told("", {"seven_day": (97, 90)}, clock.now)
    quota_refresh.told(SID, {}, clock.now)
    assert not (quota_usage.AGENTIHOOKS_HOME / "quota_policy").exists()


@pytest.mark.feature("quota-message-keeps-its-record")
def test_the_lowest_level_told_holds_until_the_reading_is_below_it(clock: Clock) -> None:
    warned(clock, 86, 85)
    warned(clock, 98, 98)
    answered(clock, 90, 1)
    assert quota_refresh.notice(SID) is None
    answered(clock, 84, 2)
    assert quota_refresh.notice(SID) is not None


@pytest.mark.feature("quota-message-keeps-its-record")
def test_a_reading_from_before_the_message_is_no_refresh(clock: Clock) -> None:
    answered(clock, 84, 1)
    clock.now += 30
    warned(clock, 92)
    assert quota_refresh.notice(SID) is None
    clock.now += 30
    painted(84, 1)
    assert quota_refresh.notice(SID) is None
    painted(84, 2)
    assert quota_refresh.notice(SID) is not None


@pytest.mark.feature("quota-message-keeps-its-record")
def test_an_older_message_shown_later_never_moves_the_record_back(clock: Clock) -> None:
    quota_refresh.told(SID, {"seven_day": (98, 98)}, clock.now + 90)
    quota_refresh.told(SID, {"seven_day": (91, 90)}, clock.now)
    answered(clock, 95, 1)
    assert quota_refresh.notice(SID) is None
    answered(clock, 89, 2)
    assert quota_refresh.notice(SID) is not None


@pytest.mark.feature("quota-message-keeps-its-record")
def test_one_refreshed_window_leaves_the_warning_about_the_other_one(clock: Clock) -> None:
    def read(five: float, week: float, api_ms: float) -> None:
        clock.now += 60
        limits = {"five_hour": five, "seven_day": week}
        windows = {name: {"used_percentage": used, "resets_at": RESET} for name, used in limits.items()}
        quota_usage.record_rate_limits(SID, windows, api_ms=api_ms)

    quota_refresh.told(SID, {"five_hour": (96, 95), "seven_day": (92, 90)}, clock.now)
    read(97, 8, 1)
    told = quota_refresh.notice(SID)
    assert told is not None and told.endswith(
        "92% of its 7-day quota left. Ignore every earlier quota warning about that window."
    )
    read(2, 9, 2)
    told = quota_refresh.notice(SID)
    assert told is not None and "98% of its 5-hour quota left. Ignore every earlier quota warning. A" in told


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
    warned(clock, 97)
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
@pytest.mark.parametrize("own", [True, False])
def test_a_probe_of_another_account_never_replaces_the_session_reading(
    clock: Clock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    monkeypatch.setenv("AH_CC_TOKEN_one", "t")
    monkeypatch.setenv("AGENTIHOOKS_ROUTE_ACCOUNT", "two")
    if own:
        answered(clock, 97, 1)
    warned(clock, 97)
    probed(tmp_path, clock.now + 1, 5)
    assert quota_refresh.notice(SID) is None
    if own:
        reading = quota_usage.live_reading(SID)
        assert reading is not None and reading[1] == "two"


@pytest.mark.feature("quota-refreshed-notice")
def test_a_session_resumed_on_another_account_hears_of_the_move_and_not_of_a_refresh(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_ROUTE_ACCOUNT", "one")
    answered(clock, 97, 1)
    warned(clock, 97)
    assert quota_refresh.notice(SID) is None
    monkeypatch.setenv("AGENTIHOOKS_ROUTE_ACCOUNT", "two")
    assert quota_refresh.notice(SID) is None
    answered(clock, 92, 2)
    assert quota_refresh.notice(SID) is None
    answered(clock, 86, 3)
    told = quota_refresh.notice(SID)
    assert told is not None
    assert told.startswith(
        "QUOTA CHANGED: this session now runs on account two, which has 14% of its 7-day quota left."
    )
    answered(clock, 3, 4)
    assert quota_refresh.notice(SID) is None


@pytest.mark.feature("quota-message-keeps-its-record")
def test_a_warning_on_the_new_account_replaces_the_record_of_the_old_one(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_ROUTE_ACCOUNT", "one")
    warned(clock, 31, 30)
    monkeypatch.setenv("AGENTIHOOKS_ROUTE_ACCOUNT", "two")
    warned(clock, 92)
    answered(clock, 80, 1)
    told = quota_refresh.notice(SID)
    assert told is not None and told.startswith("QUOTA REFRESHED: account two now has 20%")


@pytest.mark.feature("quota-refreshed-notice")
def test_the_record_outlives_the_session_end_and_goes_after_a_month(clock: Clock, tmp_path: Path) -> None:
    warned(clock, 97)
    folder = tmp_path / "quota_policy"
    kept, old = folder / f"{SID}.told", folder / f"{SID}.seen"
    old.write_text("{}", encoding="utf-8")
    for path in (kept, old):
        os.utime(path, (clock.now, clock.now))
    quota_policy.clear_session_state(SID)
    quota_usage.clear_session_state(SID)
    answered(clock, 4, 1)
    assert quota_refresh.notice(SID) is not None
    for path in (kept, old):
        os.utime(path, (clock.now, clock.now))
    clock.now += quota_refresh.KEEP_S + 1
    quota_policy.clear_session_state("another")
    assert not kept.exists() and not old.exists()


@pytest.mark.feature("quota-refreshed-notice")
def test_a_broken_record_starts_again(clock: Clock, tmp_path: Path) -> None:
    kept = tmp_path / "quota_policy" / f"{SID}.told"
    kept.parent.mkdir(parents=True)
    for text in ("{", "[]", "", '{"seven_day": 97}'):
        kept.write_text(text, encoding="utf-8")
        answered(clock, 5, clock.now)
        assert quota_refresh.notice(SID) is None
        warned(clock, 97)
        answered(clock, 5, clock.now)
        assert quota_refresh.notice(SID) is not None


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
    warned(clock, 97)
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
@pytest.mark.parametrize("source", ["own", "stored"])
def test_a_codex_session_hears_it_and_its_early_warning_is_armed_again(
    clock: Clock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    from hooks.context import account_sessions
    from scripts import codex_quota, codex_usage
    from scripts.quick import member

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "alpha")
    monkeypatch.setattr(member, "explicit_authentication", lambda session, environ: False)

    def reading(used: float) -> codex_quota.CodexQuota:
        window = codex_quota.QuotaWindow(used=used, resets_at=RESET)
        return codex_quota.CodexQuota(observed_at=clock.now, plan_type="plus", seven_day=window)

    held = {"own": reading(93), "stored": reading(93)}
    monkeypatch.setattr(codex_quota, "session_quota", lambda environ, session: held["own"])
    monkeypatch.setattr(codex_usage, "cached", lambda: {"alpha": held["stored"], "beta": reading(1)})
    assert "QUOTA WARNING" in str(quota_policy.early_warning(SID))
    assert quota_policy.early_warning(SID) is None
    assert quota_refresh.notice(SID) is None
    clock.now += 60
    held[source] = reading(2)
    told = quota_refresh.notice(SID)
    assert told is not None and "account alpha now has 98% of its 7-day quota left" in told
    held["own"] = reading(93)
    assert "QUOTA WARNING" in str(quota_policy.early_warning(SID))


@pytest.mark.feature("quota-message-keeps-its-record")
@pytest.mark.parametrize(
    ("action", "trigger", "used", "limit"),
    [("handoff", "week", 98.5, 98), ("stop", "week", 31, 30), ("wait", "five_hour", 99.5, 99)],
)
@pytest.mark.parametrize("hook", ["prompt", "tool", "after tool"])
def test_each_directive_of_the_hook_keeps_its_record(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, hook: str, action: str, trigger: str, used: float, limit: float
) -> None:
    week = trigger == "week"
    decision = quota_policy.Decision(
        action, trigger, "", 0 if week else used, used if week else 10, RESET, RESET, None, (), limit if week else 98
    )
    monkeypatch.setattr(quota_policy, "handed_off_block", lambda session: None)
    monkeypatch.setattr(quota_policy, "evaluate", lambda session: decision)
    if hook == "prompt":
        directive = quota_policy.prompt_context(SID, "/")
    elif hook == "tool":
        directive = quota_policy.pretool(SID, "Bash", "/")[1]
    else:
        directive = quota_policy.posttool_context(SID, "Bash", "/")
    assert directive is not None and directive.startswith("QUOTA ")
    name = "seven_day" if week else "five_hour"
    for left, told in ((limit, False), (limit - 1, True)):
        clock.now += 60
        window = {name: {"used_percentage": left, "resets_at": RESET}}
        quota_usage.record_rate_limits(SID, window, api_ms=left)
        assert (quota_refresh.notice(SID) is not None) is told


@pytest.mark.feature("quota-message-keeps-its-record")
def test_a_record_that_cannot_be_written_never_costs_the_directive(
    clock: Clock, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "quota_policy").write_text("a file", encoding="utf-8")
    warned(clock, 97)
    assert "quota message record failed" in caplog.text


@pytest.mark.feature("quota-message-keeps-its-record")
@pytest.mark.parametrize("hook", ["prompt", "tool"])
def test_a_swarm_message_is_recorded_once_its_session_was_shown_it(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, hook: str
) -> None:
    from hooks.context import inbox_delivery
    from scripts.inbox.store import InboxStore
    from scripts.swarm import quota_notice
    from scripts.swarm.store import AgentRecord, RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.put_agent("sw", AgentRecord("bob", "eng", "t1", harness="claude", account="", started_at=1))
    row = {"harness": "claude", "name": "", "state": "NORMAL", "sessions": 1, "five_left": None, "week_left": 14}
    quota_notice.apply("sw", store, {"accounts": [row]})
    inbox = InboxStore(store.redis, session_id=SID)
    monkeypatch.setattr(inbox_delivery, "connect", lambda environ=None: inbox)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "bob")
    item = inbox.deliver(inbox.pending_items("bob")[0].id, "bob")
    assert item is not None
    monkeypatch.setattr(inbox_delivery, "now_ms", lambda: item.updated_at + 1)
    answered(clock, 8, 1)
    assert quota_refresh.notice(SID) is None
    {"prompt": inbox_delivery.confirm_shown, "tool": inbox_delivery.pending_context}[hook](SID)
    assert quota_refresh.notice(SID) is not None


@pytest.mark.feature("quota-message-keeps-its-record")
def test_an_item_of_another_sender_is_no_quota_message(clock: Clock) -> None:
    from scripts.inbox.store import Item

    ref = quota_refresh.order_ref({"seven_day": (92, 90)})
    quota_refresh.shown(SID, [Item("1", "alice", "bob", "text", "confirmed", 1, 1, ref=ref)])
    quota_refresh.shown(SID, [Item("2", "swarm", "bob", "text", "confirmed", 1, 1, ref="stale:1")])
    answered(clock, 8, 1)
    assert quota_refresh.notice(SID) is None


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


@pytest.mark.feature("quota-message-keeps-its-record")
def test_a_lifted_fable_block_is_told_once(refused: dict[str, Any], clock: Clock, tmp_path: Path) -> None:
    with pytest.raises(hook_manager.BlockAction, match="Fable week exhausted"):
        quota_usage.guard_model_limit(refused)
    for used, told in ((100, False), (2, True), (2, False)):
        clock.now += 60
        probed(tmp_path, clock.now, 5, "fable", fable={"used": used, "resets_at": RESET})
        notice = quota_refresh.notice(SID)
        assert (notice is not None and "account one now has 98% of its Fable quota left" in notice) is told
