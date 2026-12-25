import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import hook_manager
from hooks.context import operator_mode

pytestmark = pytest.mark.unit

SID = "worker-session"


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path / "ledgers"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@123456-0001")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "t1")
    monkeypatch.setattr("hooks.context.conditions.stop_block", lambda payload: None)
    return {"session_id": SID}


@pytest.mark.parametrize(
    "text",
    [
        "Should I continue with the change?",
        "Please type yes in this pane to continue.",
        "Waiting for your confirmation before I proceed.",
        "Reply with your approval and I will continue.",
    ],
)
@pytest.mark.feature("worker-no-typed-pane-waits")
def test_unattended_worker_gets_one_stop_correction(worker: dict[str, str], text: str) -> None:
    payload = {**worker, "last_assistant_message": text}
    correction = hook_manager._stop_block_for(payload)
    assert correction and "agentihooks msg send master@demo" in correction
    assert "independent work" in correction
    assert "operator on" not in correction
    assert hook_manager._stop_block_for(payload) is None
    assert hook_manager._stop_block_for({**payload, "last_assistant_message": "May I proceed?"}) is None


@pytest.mark.parametrize(
    "text",
    [
        "The change is on dev and its checks passed.",
        "Sent the question to master@demo: should the scope change?",
        "The master must decide whether to proceed.",
        "The regression covers the question:\n\n> Should I continue?",
        "Example:\n```text\nShould I continue?\n```",
    ],
)
@pytest.mark.feature("worker-no-typed-pane-waits")
def test_worker_reports_and_questions_routed_to_master_pass(worker: dict[str, str], text: str) -> None:
    assert hook_manager._stop_block_for({**worker, "last_assistant_message": text}) is None


@pytest.mark.feature("worker-no-typed-pane-waits")
def test_present_operator_pane_keeps_its_question(worker: dict[str, str]) -> None:
    operator_mode.observe(SID, "operator on", True)
    assert hook_manager._stop_block_for({**worker, "last_assistant_message": "Should I continue?"}) is None
    assert operator_mode.question_block("AskUserQuestion", SID) == ""


@pytest.mark.feature("worker-no-typed-pane-waits")
def test_standalone_pane_keeps_its_question(worker: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SWARM_TASK"):
        monkeypatch.delenv(key)
    assert hook_manager._stop_block_for({**worker, "last_assistant_message": "Should I continue?"}) is None


@pytest.mark.feature("worker-no-typed-pane-waits")
def test_master_pane_keeps_its_existing_question_policy(
    worker: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "master@123456-0001")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    assert hook_manager._stop_block_for({**worker, "last_assistant_message": "Should I continue?"}) is None


@pytest.mark.feature("worker-no-typed-pane-waits")
def test_ledger_bound_worker_without_swarm_environment_is_corrected(
    worker: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = tmp_path / "ledgers" / ".sessions"
    sessions.mkdir(parents=True)
    (sessions / f"{SID}.json").write_text(json.dumps({"slug": "demo", "name": "engineer@123456-0001"}))
    for key in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SWARM_TASK"):
        monkeypatch.delenv(key)
    correction = hook_manager._stop_block_for({**worker, "last_assistant_message": "Should I continue?"})
    assert correction and "master@demo" in correction


@pytest.mark.parametrize(
    "record",
    [
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Proceed?"}]}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "phase": "final_answer",
                "content": [{"type": "output_text", "text": "Proceed?"}],
            },
        },
        {"type": "assistant.message", "data": {"content": "Proceed?"}},
    ],
)
@pytest.mark.feature("worker-no-typed-pane-waits")
def test_stop_reads_final_answer_when_harness_supplies_only_a_transcript(
    worker: dict[str, str], tmp_path: Path, record: dict[str, object]
) -> None:
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(json.dumps(record) + "\n")
    correction = hook_manager._stop_block_for({**worker, "transcript_path": str(transcript)})
    assert correction and "master@demo" in correction


@pytest.mark.feature("worker-no-typed-pane-waits")
def test_stop_correction_runs_before_marking_worker_idle(
    worker: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    heartbeat = Mock()
    monkeypatch.setattr(hook_manager, "_swarm_heartbeat", heartbeat)
    with pytest.raises(hook_manager.BlockAction, match="master@demo"):
        hook_manager.on_stop({**worker, "last_assistant_message": "Should I continue?"})
    heartbeat.assert_not_called()


@pytest.mark.feature("worker-no-typed-pane-waits")
def test_worker_start_receives_inbox_and_verified_relay_guidance(
    worker: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    injected = Mock()
    monkeypatch.setattr("hooks.common.inject_context", injected)
    monkeypatch.setattr("hooks.lifecycle.guard.session_event", Mock())
    monkeypatch.setattr(hook_manager, "_run_start_conditions", Mock(side_effect=RuntimeError("after startup rule")))
    with pytest.raises(RuntimeError, match="after startup rule"):
        hook_manager.on_session_start(worker)
    text = " ".join(str(call.args[0]) for call in injected.call_args_list)
    assert "master@demo" in text
    assert "ledger" in text and "quoted" in text
    assert "independent work" in text


@pytest.mark.feature("worker-no-typed-pane-waits")
def test_worker_tool_refusal_does_not_request_a_presence_phrase(worker: dict[str, str]) -> None:
    refusal = hook_manager._operator_question({**worker, "tool_name": "AskUserQuestion"})
    assert "master@demo" in refusal
    assert "operator on" not in refusal
