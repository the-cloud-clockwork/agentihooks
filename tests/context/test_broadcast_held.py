"""A standing broadcast goes into a session once, again only when its text changed or a compaction removed it."""

from collections.abc import Callable
from pathlib import Path

import pytest

from hooks import hook_manager
from hooks.context import broadcast
from hooks.targets import emitter

SID = "held-session"
SIGNALS = "[Active Signals]\none signal"


@pytest.fixture(autouse=True)
def _feed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(broadcast, "_broadcast_path", lambda: tmp_path / "broadcast.json")
    monkeypatch.setattr(broadcast, "_delivery_state_path", lambda: tmp_path / "delivery.json")
    monkeypatch.setattr(broadcast, "_get_session_channels", lambda session_id: ["brain"])
    monkeypatch.setattr(broadcast, "BROADCAST_MIN_INTERVAL_SEC", 0)
    monkeypatch.setattr(emitter, "_forced", False)
    monkeypatch.setattr(emitter, "_buffer", [])


def _publish(text: str = SIGNALS, severity: str = "warning") -> list[str]:
    entry = {"message": text, "severity": severity, "persistent": True, "source": "brain-adapter"}
    return broadcast.reconcile_channel_broadcasts("brain", [{**entry, "origin": {"id": "signals"}}])["created_ids"]


def _republish(text: str = SIGNALS) -> list[str]:
    broadcast.clear_broadcasts(channel="brain")
    return _publish(text)


@pytest.fixture
def prompt(capsys: pytest.CaptureFixture[str]) -> Callable[..., str]:
    def said(session: str = SID) -> str:
        broadcast.check_and_inject_broadcasts(session)
        return capsys.readouterr().out

    return said


@pytest.mark.feature("standing-broadcast-sent-once")
def test_the_same_text_is_sent_once(prompt: Callable[..., str]) -> None:
    _publish()
    assert "one signal" in prompt()
    assert prompt() == ""


@pytest.mark.feature("standing-broadcast-sent-once")
def test_the_same_text_under_a_new_id_is_not_sent_again(prompt: Callable[..., str]) -> None:
    _publish()
    assert "one signal" in prompt()
    created = _republish()
    assert created
    assert broadcast.get_broadcast_context(SID, created) is None
    assert prompt() == ""
    _republish()
    assert not broadcast.get_pretool_context(SID)


@pytest.mark.feature("standing-broadcast-sent-once")
def test_changed_text_is_sent_at_once_and_so_is_the_text_that_returns(
    prompt: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broadcast, "BROADCAST_MIN_INTERVAL_SEC", 300)
    _publish()
    assert "one signal" in prompt()
    _publish("[Active Signals]\ntwo signals")
    assert "two signals" in prompt()
    _publish()
    assert "one signal" in prompt()
    assert prompt() == ""


@pytest.mark.feature("standing-broadcast-sent-once")
def test_a_compaction_sends_the_text_once_more(prompt: Callable[..., str]) -> None:
    _publish()
    assert "one signal" in prompt() and "one signal" in prompt("other")
    hook_manager.on_pre_compact({"session_id": SID})
    assert "one signal" in prompt()
    assert prompt() == "" and prompt("other") == ""


@pytest.mark.feature("standing-broadcast-sent-once")
def test_the_compaction_of_a_sub_agent_keeps_what_its_session_holds(prompt: Callable[..., str]) -> None:
    _publish()
    assert "one signal" in prompt() and "one signal" in prompt("helper")
    hook_manager.on_pre_compact({"session_id": SID, "agent_id": "helper"})
    assert "one signal" in prompt("helper")
    assert prompt() == ""


@pytest.mark.parametrize("severity", ["critical", "nuclear"])
@pytest.mark.feature("standing-broadcast-sent-once")
def test_a_critical_message_keeps_its_repeat(prompt: Callable[..., str], severity: str) -> None:
    _publish(severity=severity)
    assert "one signal" in prompt() and "one signal" in prompt()


@pytest.mark.feature("standing-broadcast-sent-once")
def test_a_fleet_message_repeats_until_it_is_acknowledged(prompt: Callable[..., str]) -> None:
    fleet = {"swarm": "s", "broadcast_id": "b", "session": SID, "revision": 1}
    entry = {"id": "f1", "message": "freeze", "severity": "alert", "persistent": True, "fleet": fleet}
    broadcast.cache_fleet_broadcasts([{**entry, "created_at": "", "expires_at": "2999-01-01T00:00:00Z"}])
    assert "freeze" in prompt() and "freeze" in prompt()
    broadcast.acknowledge_broadcast(SID, "f1")
    assert prompt() == ""


@pytest.mark.parametrize("switch", ["BROADCAST_PERSISTENT_THROTTLE", "BROADCAST_DEDUP_BY_HASH"])
@pytest.mark.feature("standing-broadcast-sent-once")
def test_either_switch_brings_the_repeat_back(
    prompt: Callable[..., str], monkeypatch: pytest.MonkeyPatch, switch: str
) -> None:
    monkeypatch.setattr(broadcast, switch, False)
    _publish()
    assert "one signal" in prompt() and "one signal" in prompt()


@pytest.mark.feature("standing-broadcast-sent-once")
def test_text_the_event_budget_left_out_comes_with_the_next_prompt(
    prompt: Callable[..., str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("hooks.config.HOOK_INJECTION_MAX_CHARS", 3000)
    monkeypatch.setattr(emitter, "_forced", True)
    monkeypatch.setattr(emitter, "_plain", True)
    _publish()
    emitter.buffer_context("rule\n" * 700, "enforcement")
    prompt()
    emitter.flush("SessionStart")
    assert "one signal" not in capsys.readouterr().out
    prompt()
    emitter.flush("UserPromptSubmit")
    assert "one signal" in capsys.readouterr().out
    prompt()
    emitter.flush("UserPromptSubmit")
    assert capsys.readouterr().out == ""


@pytest.mark.feature("standing-broadcast-sent-once")
def test_text_a_tool_call_brought_is_not_repeated_by_the_prompt(prompt: Callable[..., str]) -> None:
    said = broadcast.get_broadcast_context(SID, _publish())
    assert said
    broadcast.record_told(SID, f"before\n\n{said}\n\nafter")
    assert prompt() == ""


@pytest.mark.feature("standing-broadcast-sent-once")
def test_text_cut_from_a_tool_call_comes_with_the_prompt(prompt: Callable[..., str]) -> None:
    said = broadcast.get_broadcast_context(SID, _publish())
    assert said
    broadcast.record_told(SID, said[: said.index("signal")])
    assert "one signal" in prompt()


@pytest.mark.feature("standing-broadcast-sent-once")
def test_text_only_a_sub_agent_saw_still_reaches_its_session(prompt: Callable[..., str]) -> None:
    said = broadcast.get_broadcast_context(SID, _publish())
    assert said
    broadcast.record_told(SID, said, "helper")
    assert prompt("helper") == ""
    assert "one signal" in prompt()


@pytest.fixture
def _only_broadcasts(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config

    for flag in (
        "BRAIN_ENABLED",
        "ENFORCEMENT_INJECTION_ENABLED",
        "RETRY_BREAKER_ENABLED",
        "QUOTA_POLICY_ENABLED",
        "QUOTA_USAGE_INJECTION_ENABLED",
    ):
        monkeypatch.setattr(config, flag, False)


@pytest.mark.usefixtures("_only_broadcasts")
@pytest.mark.feature("standing-broadcast-sent-once")
def test_a_tool_call_records_what_its_context_carried(
    prompt: Callable[..., str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(emitter, "_forced", True)
    _publish()
    hook_manager.on_pre_tool_use({"session_id": SID, "tool_name": "Unknown", "tool_input": {}})
    assert "one signal" in capsys.readouterr().out
    monkeypatch.setattr(emitter, "_forced", False)
    assert prompt() == ""


@pytest.mark.usefixtures("_only_broadcasts")
@pytest.mark.parametrize(("cap", "held"), [(60, False), (None, True)])
@pytest.mark.feature("standing-broadcast-sent-once")
def test_text_the_host_cut_from_a_tool_call_comes_with_the_prompt(
    prompt: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cap: int | None,
    held: bool,
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "copilot")
    monkeypatch.setattr(emitter, "capability_cap", lambda event: cap)
    _publish()
    hook_manager.on_pre_tool_use({"session_id": SID, "tool_name": "Unknown", "tool_input": {}})
    emitter.flush("PreToolUse")
    assert ("one signal" in capsys.readouterr().out) is held
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    assert ("one signal" in prompt()) is not held
