"""A question an MCP server asks: declined in a swarm pane while the operator is away, his in every other session."""

import json
from pathlib import Path

import pytest

from hooks import hook_manager
from hooks.context import master_coding, operator_mode
from scripts import install

pytestmark = pytest.mark.unit

SID = "asked-pane"
DECLINED = {"hookSpecificOutput": {"hookEventName": "Elicitation", "action": "decline"}}


@pytest.fixture(autouse=True)
def unbound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK", "AGENTIHOOKS_AGENT_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path / "ledgers"))


def _seat(monkeypatch: pytest.MonkeyPatch, name: str, task: str) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", task)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)


def _answer(capsys: pytest.CaptureFixture[str]) -> object:
    """What Claude Code reads back; None leaves the question to the user."""
    capsys.readouterr()
    hook_manager.EVENT_HANDLERS["Elicitation"](
        {
            "hook_event_name": "Elicitation",
            "session_id": SID,
            "mcp_server_name": "agentihooks",
            "message": "Clear all enforcements?",
            "mode": "form",
        }
    )
    out = capsys.readouterr().out
    return json.loads(out) if out.strip() else None


@pytest.mark.feature("elicitation-declined-operator-away")
def test_a_swarm_worker_declines_while_the_operator_is_absent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _seat(monkeypatch, "engineer@1", "t-one")
    assert _answer(capsys) == DECLINED


@pytest.mark.feature("elicitation-declined-operator-away")
@pytest.mark.parametrize(("agent", "task"), [("engineer@1", "t-one"), ("master@1", "master")])
def test_operator_on_leaves_the_question_to_him_until_operator_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], agent: str, task: str
) -> None:
    _seat(monkeypatch, agent, task)
    operator_mode.observe(SID, "operator on", typed=True)
    assert _answer(capsys) is None
    operator_mode.observe(SID, "operator off", typed=True)
    assert _answer(capsys) == DECLINED


@pytest.mark.feature("elicitation-declined-operator-away")
def test_the_master_seat_declines_while_the_operator_is_absent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _seat(monkeypatch, "master@1", "master")
    assert _answer(capsys) == DECLINED


@pytest.mark.feature("elicitation-declined-operator-away")
def test_a_master_seat_taken_by_hand_declines_while_the_operator_is_absent(capsys: pytest.CaptureFixture[str]) -> None:
    master_coding.record_seat(SID, "demo", "master@1")
    assert _answer(capsys) == DECLINED


@pytest.mark.feature("elicitation-declined-operator-away")
def test_a_session_outside_a_swarm_keeps_its_question(capsys: pytest.CaptureFixture[str]) -> None:
    assert _answer(capsys) is None


@pytest.mark.feature("elicitation-declined-operator-away")
def test_the_base_settings_send_every_elicitation_to_the_hooks() -> None:
    base = json.loads((install.PROFILES_DIR / "_base" / "settings.base.json").read_text())
    (group,) = base["hooks"]["Elicitation"]
    assert "matcher" not in group
    assert group["hooks"] == base["hooks"]["PermissionRequest"][0]["hooks"]
