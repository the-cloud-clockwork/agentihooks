from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks import config, hook_manager
from hooks.context import branch_guard, prod_lockdown
from hooks.targets.normalizer import normalize_payload


@pytest.fixture(autouse=True)
def isolated_signals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branch_guard, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(prod_lockdown, "AGENTIHOOKS_HOME", tmp_path)
    for flag in (
        "BRAIN_WRITER_ENABLED",
        "BROADCAST_ENABLED",
        "FILE_READ_CACHE_ENABLED",
        "RETRY_BREAKER_ENABLED",
        "CONTEXT_AUDIT_ENABLED",
    ):
        monkeypatch.setattr(config, flag, False)
    for name in ("_request_trace_flush", "_hive_join", "_end_documentation_session"):
        monkeypatch.setattr(hook_manager, name, Mock())
    monkeypatch.setattr("hooks.lifecycle.guard.session_event", Mock())
    monkeypatch.setattr("hooks._async.fork_and_call", Mock())
    monkeypatch.setattr("hooks.targets.normalizer.codex_rollout_path", Mock(return_value=""))
    monkeypatch.setattr("hooks.targets.normalizer.copilot_events_path", Mock(return_value=""))


@pytest.fixture(params=("claude", "codex", "copilot"))
def harness(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    target = str(request.param)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    return target


def _seed_signals() -> None:
    for identity in ("parent", "child", "unrelated"):
        branch_guard.set_branch_signal(identity)
        branch_guard.set_pr_signal(identity)
        branch_guard.increment_pr_counter(identity)
        prod_lockdown.set_release_signal(identity)
        prod_lockdown.set_bypass(identity)
        prod_lockdown.set_hotfix_signal(identity)


def _signals(identity: str) -> tuple[bool, bool, bool, bool, int]:
    return (
        branch_guard._has_branch_signal(identity),
        branch_guard._has_pr_signal(identity),
        prod_lockdown._has_release_signal(identity),
        prod_lockdown.is_bypass_active(identity),
        branch_guard._get_pr_counter(identity),
    )


def _dispatch(target: str, event: str, agent: str | None, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    if target == "copilot":
        monkeypatch.setenv(
            "AGENTIHOOKS_COPILOT_EVENT", {"SubagentStop": "subagentStop", "SessionEnd": "sessionEnd"}[event]
        )
        payload: dict[str, Any] = {"sessionId": "parent"}
        if agent is not None:
            payload.update(
                agentId=agent, agentName="explorer", agentType="Explore", response="Done", stopReason="end_turn"
            )
    else:
        payload = {"hook_event_name": event, "session_id": "parent"}
        if agent is not None:
            payload["agent_id"] = agent
    normalized = normalize_payload(payload)
    hook_manager.EVENT_HANDLERS[normalized["hook_event_name"]](normalized)
    return normalized


@pytest.mark.parametrize("agent", [None, ""])
@pytest.mark.feature("subagent-stop-preserves-session-signals")
def test_unnamed_subagent_stop_preserves_all_signals(
    harness: str, agent: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_signals()

    _dispatch(harness, "SubagentStop", agent, monkeypatch)

    for identity in ("parent", "child", "unrelated"):
        assert _signals(identity) == (True, True, True, True, 1)


@pytest.mark.feature("subagent-stop-preserves-session-signals")
def test_named_subagent_stop_clears_only_its_signals(harness: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_signals()

    normalized = _dispatch(harness, "SubagentStop", "child", monkeypatch)

    assert _signals("parent") == (True, True, True, True, 1)
    assert _signals("child") == (False, False, False, False, 0)
    assert _signals("unrelated") == (True, True, True, True, 1)
    assert normalized["agent_id"] == "child"


@pytest.mark.feature("subagent-stop-preserves-session-signals")
def test_session_end_clears_only_the_session_signals(harness: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_signals()

    _dispatch(harness, "SessionEnd", None, monkeypatch)

    assert _signals("parent") == (False, False, False, False, 0)
    assert not prod_lockdown._has_hotfix_signal("parent")
    for identity in ("child", "unrelated"):
        assert _signals(identity) == (True, True, True, True, 1)
        assert prod_lockdown._has_hotfix_signal(identity)


@pytest.mark.parametrize("canonical,expected", [(None, "child"), ("", "child"), ("canonical", "canonical")])
@pytest.mark.feature("subagent-stop-preserves-session-signals")
def test_copilot_agent_identity_obeys_alias_precedence(
    canonical: str | None, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "copilot")
    payload: dict[str, Any] = {"agentId": "child"}
    if canonical is not None:
        payload["agent_id"] = canonical

    assert normalize_payload(payload)["agent_id"] == expected
