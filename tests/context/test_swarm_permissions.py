import json

import pytest

from hooks import hook_manager as hm


@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
@pytest.mark.parametrize("lane", ["eng", "ci", "plan", "master", ""])
@pytest.mark.parametrize("subagent", [False, True])
def test_swarm_permission_requests_are_denied_without_a_prompt(monkeypatch, capsys, target, lane, subagent):
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "swarm")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_LANE", lane)
    payload = {
        "hook_event_name": "PermissionRequest",
        "tool_name": "Bash",
        "tool_input": {"command": "date"},
        "permission_mode": "bypassPermissions",
    }
    if subagent:
        payload["agent_id"] = "restricted-reviewer"
        payload["agent_type"] = "code-reviewer"

    hm.EVENT_HANDLERS["PermissionRequest"](payload)

    reason = (
        "Denied Bash: swarm sessions and subagents cannot wait for permission. "
        "Use an allowed tool or report the missing capability through the swarm inbox."
    )
    output = json.loads(capsys.readouterr().out)
    if target == "claude":
        assert output == {
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": {"behavior": "deny", "message": reason},
            }
        }
    elif target == "codex":
        assert output == {
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    else:
        assert output == {"decision": "block", "reason": reason}


@pytest.mark.parametrize("swarm", [None, ""])
def test_non_swarm_permission_requests_keep_their_existing_behavior(monkeypatch, capsys, swarm):
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    if swarm is None:
        monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    else:
        monkeypatch.setenv("AGENTIHOOKS_SWARM", swarm)
    hm.EVENT_HANDLERS["PermissionRequest"]({"tool_name": "Bash", "tool_input": {"command": "date"}})
    assert capsys.readouterr().out == ""


UNATTENDED = (
    "Denied Bash: this session runs with permissions skipped and nobody answers a question on its screen. The "
    "harness asks for this call in every mode, so give it a form it does not ask about: for a removal one literal "
    "absolute path a call, or agentihooks scratch rm <dir>, and keep the text of such a command in a file. Only the "
    "operator's typed operator on opens this prompt."
)


def _ask(mode: str | None) -> dict[str, object]:
    payload: dict[str, object] = {"tool_name": "Bash", "tool_input": {"command": "date"}, "session_id": "solo"}
    return payload if mode is None else {**payload, "permission_mode": mode}


@pytest.fixture
def alone(monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)


@pytest.mark.feature("prompt-guard-every-session")
def test_a_request_under_skipped_permissions_outside_a_swarm_is_denied_without_a_prompt(alone, capsys):
    hm.EVENT_HANDLERS["PermissionRequest"](_ask("bypassPermissions"))
    assert json.loads(capsys.readouterr().out) == {
        "hookSpecificOutput": {
            "hookEventName": "PermissionRequest",
            "decision": {"behavior": "deny", "message": UNATTENDED},
        }
    }


@pytest.mark.feature("prompt-guard-every-session")
@pytest.mark.parametrize("mode", [None, "default", "acceptEdits", "plan"])
def test_a_request_in_a_mode_that_asks_still_reaches_the_screen(alone, capsys, mode):
    hm.EVENT_HANDLERS["PermissionRequest"](_ask(mode))
    assert capsys.readouterr().out == ""


@pytest.mark.feature("prompt-guard-every-session")
def test_typed_operator_on_opens_the_prompt_under_skipped_permissions(alone, capsys):
    from hooks.context import operator_mode

    operator_mode._save("solo", {"on": True})
    operator_mode._save("off", {"on": False})
    hm.EVENT_HANDLERS["PermissionRequest"](_ask("bypassPermissions"))
    assert capsys.readouterr().out == ""
    assert operator_mode.typed_on("solo")
    assert not operator_mode.typed_on("off")
    assert not operator_mode.typed_on("never-seen")
    assert not operator_mode.typed_on("")
    assert not operator_mode.typed_on(None)
