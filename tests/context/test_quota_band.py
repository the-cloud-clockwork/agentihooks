"""The quota banner goes out when the week enters another band, and stays silent inside one."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import quota_refresh, quota_usage
from scripts.feature_checks import week_only_banner
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

SID = "band-session"


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(quota_usage, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(quota_usage, "_router_reading", lambda: None)
    return tmp_path / "quota_usage"


def _week(left: float) -> dict[str, float]:
    return {"used_percentage": 100 - left, "resets_at": 4_000_000_000}


def _read(week_left: float, five_left: float | None = None, session: str = SID) -> None:
    windows: dict[str, Any] = {"seven_day": _week(week_left)}
    if five_left is not None:
        windows["five_hour"] = {"used_percentage": 100 - five_left, "resets_at": time.time() + 3_600}
    quota_usage.record_rate_limits(session, windows, {})


def _told(week_left: float, five_left: float | None = None, session: str = SID) -> bool:
    _read(week_left, five_left, session)
    return quota_usage.banner_on_change(session) is not None


@pytest.mark.feature("quota-banner-by-band")
def test_the_same_band_stays_silent_after_the_first_banner() -> None:
    assert _told(75)
    assert [_told(left) for left in (75, 70, 61, 60)] == [False] * 4


@pytest.mark.parametrize(("above", "below"), [(50, 49), (25, 24), (10, 9), (5, 4)])
@pytest.mark.feature("quota-banner-by-band")
def test_each_level_starts_a_band_in_both_directions(above: float, below: float) -> None:
    assert _told(above) and _told(below)
    assert not _told(below)
    assert _told(above)


@pytest.mark.feature("quota-banner-by-band")
def test_a_five_hour_figure_neither_tells_again_nor_has_a_line() -> None:
    _read(80, 80)
    week = "7D REMAINING: 80% | resets Tue 07:06 UTC"
    assert (quota_usage.banner_on_change(SID) or "").splitlines()[1:] == [week]
    assert [_told(80, five) for five in (59, 30, 0, 100, None)] == [False] * 5
    _read(30, 0)
    banner = quota_usage.banner_on_change(SID) or ""
    assert "7D REMAINING: 30%" in banner and "5H" not in banner


@pytest.mark.feature("quota-banner-by-band")
def test_a_reading_of_five_hours_alone_tells_nothing_and_keeps_the_week_told() -> None:
    five = {"five_hour": {"used_percentage": 95, "resets_at": time.time() + 3_600}}
    quota_usage.record_rate_limits(SID, five, {})
    assert quota_usage.banner_on_change(SID) is None
    assert _told(80)
    quota_usage.record_rate_limits(SID, five, {})
    assert quota_usage.banner_on_change(SID) is None
    assert not _told(80)


@pytest.mark.feature("quota-banner-by-band")
def test_a_record_that_still_names_the_five_hours_tells_nothing_again(folder: Path) -> None:
    folder.mkdir(parents=True)
    (folder / f"{SID}.band").write_text(json.dumps({"five_hour": 3, "seven_day": 0}), encoding="utf-8")
    assert not _told(80, 80)
    assert _told(30, 80)


@pytest.mark.feature("quota-banner-by-band")
def test_the_registered_check_passes_on_the_week_only_banner() -> None:
    assert fresh_proof.CHECKS["week-only-quota-banner"] is week_only_banner.told
    assert week_only_banner.told() is True


@pytest.mark.feature("quota-banner-by-band")
def test_the_check_fails_once_the_five_hours_count_or_the_week_stays_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    told, band = quota_usage.quota_banner_if_changed, quota_usage._bands

    def with_five_line(session: str) -> str | None:
        banner = told(session)
        return f"{banner}\n5H REMAINING: 1%" if banner else None

    def with_five_band(limits: Mapping[str, Any]) -> dict[str, int]:
        return {**band(limits), "five_hour": int(limits["five_hour"]["used_percentage"] > 40)}

    changed: tuple[tuple[str, Any], ...] = (
        ("quota_banner_if_changed", with_five_line),
        ("_bands", with_five_band),
        ("banner_on_change", lambda session: None),
    )
    for name, value in changed:
        with monkeypatch.context() as patched:
            patched.setattr(quota_usage, name, value)
            assert week_only_banner.told() is False, name


@pytest.mark.feature("quota-banner-by-band")
def test_the_banner_names_no_cadence() -> None:
    _read(75)
    banner = quota_usage.banner_on_change(SID)
    assert banner is not None and "7D REMAINING: 75%" in banner and "Shown every" not in banner


@pytest.mark.feature("quota-banner-by-band")
def test_the_banner_is_its_title_and_the_week_line() -> None:
    _read(75)
    title, week = (quota_usage.banner_on_change(SID) or "").splitlines()
    assert title == "ATTENTION TO QOUTA USAGE" and week.startswith("7D REMAINING: 75% | reset")


@pytest.mark.feature("quota-banner-by-band")
def test_no_reading_tells_nothing_and_uses_up_nothing() -> None:
    assert quota_usage.banner_on_change(SID) is None
    assert _told(75)


@pytest.mark.feature("quota-banner-by-band")
def test_each_session_is_told_on_its_own() -> None:
    assert _told(75) and _told(75, session="other")


@pytest.mark.feature("quota-banner-by-band")
def test_a_compaction_tells_the_band_once_more() -> None:
    assert _told(75)
    hook_manager.on_pre_compact({"session_id": SID})
    assert _told(75) and not _told(75)


@pytest.mark.feature("quota-banner-by-band")
def test_the_record_leaves_with_the_session_and_with_age(folder: Path) -> None:
    assert _told(75) and _told(75, session="old")
    quota_usage.clear_session_state(SID)
    assert [path.stem for path in folder.glob("*.band")] == ["old"]
    quota_refresh.sweep(time.time() + quota_refresh.KEEP_S + 60)
    assert list(folder.glob("*.band")) == []


@pytest.fixture
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config
    from hooks.targets import emitter

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(emitter, "_forced", True)
    for flag in ("BRAIN_ENABLED", "ENFORCEMENT_INJECTION_ENABLED", "RETRY_BREAKER_ENABLED"):
        monkeypatch.setattr(config, flag, False)
    monkeypatch.setattr(config, "SECRETS_MODE", "off")
    monkeypatch.setattr(config, "QUOTA_USAGE_INJECTION_ENABLED", True)


def _tool_call(capsys: pytest.CaptureFixture[str], **fields: str) -> str:
    hook_manager.on_pre_tool_use({"session_id": SID, "tool_name": "Unknown", "tool_input": {}, **fields})
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"].get("additionalContext", "") if out.strip() else ""


@pytest.mark.usefixtures("quiet")
@pytest.mark.feature("quota-banner-by-band")
def test_a_tool_call_tells_only_a_new_band(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.context.quota_policy.pretool", lambda *_a, **_k: (None, None))
    _read(75)
    assert ["REMAINING" in _tool_call(capsys) for _ in range(6)] == [True, *[False] * 5]
    _read(39)
    assert "7D REMAINING: 39%" in _tool_call(capsys)


@pytest.mark.usefixtures("quiet")
@pytest.mark.feature("quota-banner-by-band")
def test_a_sub_agent_call_does_not_use_up_the_banner_of_its_parent(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hooks.context.quota_policy.pretool", lambda *_a, **_k: (None, None))
    _read(75)
    assert "REMAINING" not in _tool_call(capsys, agent_id="helper")
    assert "REMAINING" in _tool_call(capsys)


@pytest.mark.usefixtures("quiet")
@pytest.mark.feature("quota-banner-by-band")
def test_a_policy_directive_goes_out_in_the_same_band(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hooks.context.quota_policy.pretool", lambda *_a, **_k: (None, "QUOTA: HAND OFF NOW"))
    monkeypatch.setenv("QUOTA_USAGE_TOOL_CALLS", "100")
    _read(75)
    assert quota_usage.banner_on_change(SID)
    for _ in range(2):
        text = _tool_call(capsys)
        assert "QUOTA: HAND OFF NOW" in text
        assert "7D REMAINING: 75%" in text


@pytest.mark.usefixtures("quiet")
@pytest.mark.feature("quota-banner-by-band")
def test_a_prompt_in_the_same_band_is_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr("hooks.common.inject_context", lambda text, **_options: seen.append(text))
    _read(75)
    hook_manager._prompt_quota_usage(SID)
    hook_manager._prompt_quota_usage(SID)
    assert len(seen) == 1 and "7D REMAINING: 75%" in seen[0]


@pytest.mark.usefixtures("quiet")
@pytest.mark.feature("quota-banner-by-band")
def test_a_prompt_quota_directive_forces_one_banner(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr("hooks.common.inject_context", lambda text, **_options: seen.append(text))
    monkeypatch.setattr("hooks.context.quota_policy.prompt_context", lambda *_a: "QUOTA: HAND OFF NOW")
    monkeypatch.setenv("QUOTA_USAGE_TOOL_CALLS", "100")
    _read(75)
    assert quota_usage.banner_on_change(SID)
    hook_manager._prompt_quota_policy({"cwd": ""}, SID, False)
    hook_manager._prompt_quota_usage(SID)
    assert sum("7D REMAINING: 75%" in text for text in seen) == 1
    assert any("QUOTA: HAND OFF NOW" in text for text in seen)
