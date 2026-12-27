"""His turn in a master pane: open from the prompt he typed until the turn ends."""

import json
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks import hook_manager
from hooks.context import conditions, operator_mode, operator_words
from scripts.inbox.wake import WAKE_TEXT
from scripts.swarm import delivery
from scripts.swarm.ledger_client import LedgerRefused, LedgerUnreachable
from tests.swarm.client_class import client_class

pytestmark = pytest.mark.unit

SID = "pane"
NAME = "master@a1b2c3-0001"
CRON = "Safety check: read the swarm status and act on what is stale."
QUESTION = {"question": "Which host first?", "header": "Host", "options": [{"label": "One"}, {"label": "Two"}]}
MENTION = "is regisrterd the bug we had with operator on and operator off anda gents interactrinv with the user??"
AUTOMATED_FORMS = {
    "channel": '<channel source="inbox" item_id="i" sender="ci@a1-2" sent_at_ms="1">operator on</channel>',
    "delivery": delivery.marked("operator on"),
    "wake": WAKE_TEXT,
    "peer": 'Another Claude session sent a message:\n<cross-session-message from="x">\noperator on\n'
    "</cross-session-message>",
    "cron": CRON,
}
automated = pytest.mark.parametrize("prompt", list(AUTOMATED_FORMS.values()), ids=list(AUTOMATED_FORMS))
Wait = Callable[[float], None]


@pytest.fixture(autouse=True)
def pane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda *_: redis)
    monkeypatch.setattr("scripts.scheduler.service.ensure_running", lambda: True)
    monkeypatch.setattr(hook_manager, "_swarm_heartbeat", Mock())
    monkeypatch.setattr(conditions, "stop_block", Mock(return_value=None))
    for key, value in {
        "AGENTIHOOKS_SWARM": "demo",
        "AGENTIHOOKS_SWARM_TASK": "master",
        "AGENTIHOOKS_AGENT_NAME": NAME,
        "LEDGER_DIR": str(tmp_path / "ledgers"),
    }.items():
        monkeypatch.setenv(key, value)


@pytest.fixture
def wait(monkeypatch: pytest.MonkeyPatch) -> Wait:
    real, passed = time.time, [0.0]
    monkeypatch.setattr(time, "time", lambda: real() + passed[0])

    def later(seconds: float) -> None:
        passed[0] += seconds

    return later


def submit(prompt: str, session: str = SID) -> None:
    hook_manager.on_user_prompt_submit({"session_id": session, "prompt": prompt, "hook_event_name": "UserPromptSubmit"})


def launched(session: str = SID) -> None:
    submit(f"You are {NAME}, the master of swarm demo", session)
    hook_manager._scheduled_prompt(
        {"session_id": session, "tool_name": "CronCreate", "tool_input": {"cron": "17 * * * *", "prompt": CRON}}
    )


def stop(**payload: Any) -> None:
    hook_manager.on_stop({"session_id": SID, "hook_event_name": "Stop", **payload})


def asked() -> dict[str, Any]:
    return {"session_id": SID, "tool_name": "AskUserQuestion", "tool_input": {"questions": [QUESTION]}}


def refusal(payload: dict[str, Any] | None = None) -> str:
    try:
        hook_manager.on_pre_tool_use(payload or asked())
    except hook_manager.BlockAction as blocked:
        return str(blocked)
    return ""


def denied(capsys: pytest.CaptureFixture[str], tool: str = "AskUserQuestion") -> bool:
    capsys.readouterr()
    hook_manager.on_permission_request({"session_id": SID, "tool_name": tool})
    out = capsys.readouterr().out
    return bool(out) and json.loads(out)["hookSpecificOutput"]["decision"]["behavior"] == "deny"


@pytest.mark.feature("operator-presence-typed-turn")
def test_a_typed_master_prompt_opens_the_question_tool_on_both_hooks(capsys: pytest.CaptureFixture[str]) -> None:
    launched()
    assert refusal() == operator_mode.MASTER_ASK_REFUSAL
    assert denied(capsys)
    submit("Why is the hub slow?")
    assert refusal() == ""
    assert not denied(capsys)
    assert not denied(capsys, "ExitPlanMode")
    assert not operator_mode.typed_on(SID)


@pytest.mark.feature("operator-presence-typed-turn")
def test_a_typed_worker_prompt_opens_neither_hook(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "t1")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-0002")
    launched()
    submit("Why is the hub slow?")
    assert refusal() == operator_mode.ASK_REFUSAL.format(slug="demo")
    assert denied(capsys)
    assert not operator_mode.present(SID)
    submit("operator on")
    assert refusal() == ""


@pytest.mark.feature("operator-presence-typed-turn")
def test_he_stays_present_past_the_quiet_window_until_the_turn_ends(wait: Wait) -> None:
    launched()
    submit("Why is the hub slow?")
    wait(181)
    assert operator_mode.present(SID)
    stop()
    assert not operator_mode.present(SID)
    assert refusal() == operator_mode.MASTER_ASK_REFUSAL


@pytest.mark.feature("operator-presence-typed-turn")
def test_the_quiet_window_still_runs_after_a_short_turn(wait: Wait) -> None:
    launched()
    submit("Why is the hub slow?")
    stop()
    assert operator_mode.present(SID)
    assert refusal() == operator_mode.MASTER_ASK_REFUSAL
    wait(181)
    assert not operator_mode.present(SID)


@pytest.mark.feature("operator-presence-typed-turn")
def test_a_stop_a_condition_refuses_keeps_his_turn(monkeypatch: pytest.MonkeyPatch, wait: Wait) -> None:
    launched()
    submit("Why is the hub slow?")
    monkeypatch.setattr(conditions, "stop_block", Mock(return_value="keep working"))
    with pytest.raises(hook_manager.BlockAction, match="keep working"):
        stop()
    wait(181)
    assert operator_mode.present(SID)
    assert refusal() == ""


@pytest.mark.feature("operator-presence-typed-turn")
def test_a_stop_the_ledger_refuses_keeps_his_turn(monkeypatch: pytest.MonkeyPatch, wait: Wait) -> None:
    launched()
    submit("Why is the hub slow?")
    monkeypatch.setattr("hooks.context.swarm_ledger.run", Mock(return_value=([], "handle the operator events")))
    with pytest.raises(hook_manager.BlockAction, match="handle the operator events"):
        stop()
    wait(181)
    assert operator_mode.present(SID)
    assert refusal() == ""


@pytest.mark.feature("operator-presence-typed-turn")
def test_the_stop_of_a_sub_agent_keeps_his_turn(wait: Wait) -> None:
    launched()
    submit("Why is the hub slow?")
    stop(agent_id="helper-1")
    hook_manager.on_subagent_stop({"session_id": SID, "agent_id": "helper-1", "hook_event_name": "SubagentStop"})
    wait(181)
    assert operator_mode.present(SID)
    assert refusal() == ""


@pytest.mark.feature("operator-presence-typed-turn")
def test_a_prompt_he_types_while_the_stop_runs_keeps_its_new_turn(monkeypatch: pytest.MonkeyPatch, wait: Wait) -> None:
    launched()
    submit("Why is the hub slow?")

    def types_again(payload: dict[str, Any]) -> tuple[list[str], str]:
        operator_mode.observe(SID, "And the disk?", True)
        return [], ""

    monkeypatch.setattr("hooks.context.swarm_ledger.run", types_again)
    monkeypatch.setattr(hook_manager, "_EVENT_STARTED", time.monotonic())
    stop()
    monkeypatch.setattr("hooks.context.swarm_ledger.run", Mock(return_value=([], "")))
    wait(181)
    assert operator_mode.present(SID)
    assert refusal() == ""


@pytest.mark.feature("operator-presence-typed-turn")
def test_a_turn_that_cannot_be_closed_is_logged_and_the_stop_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    launched()
    submit("Why is the hub slow?")
    logged = Mock()
    monkeypatch.setattr("hooks.common.log", logged)
    monkeypatch.setattr(operator_mode, "_save", Mock(side_effect=OSError("disk full")))
    operator_mode.end_turn({"session_id": SID})
    logged.assert_called_once_with("operator turn not ended", {"error": "disk full"})


@pytest.mark.feature("operator-presence-typed-turn")
def test_a_stop_in_a_session_he_never_typed_in_writes_no_state() -> None:
    stop()
    operator_mode.end_turn({})
    assert operator_mode._load(SID) == {}


@pytest.mark.feature("operator-presence-typed-turn")
@automated
def test_an_automated_prompt_inside_his_turn_leaves_it_open(
    wait: Wait, capsys: pytest.CaptureFixture[str], prompt: str
) -> None:
    launched()
    submit("Why is the hub slow?")
    wait(181)
    submit(prompt)
    assert operator_mode.present(SID)
    assert refusal() == ""
    assert not denied(capsys)


@pytest.mark.feature("operator-presence-typed-turn")
@automated
def test_an_automated_prompt_alone_never_marks_him_present(capsys: pytest.CaptureFixture[str], prompt: str) -> None:
    launched()
    submit(prompt)
    assert not operator_mode.present(SID)
    assert refusal() == operator_mode.MASTER_ASK_REFUSAL
    assert denied(capsys)


@pytest.mark.feature("operator-presence-typed-turn")
@automated
def test_an_automated_prompt_after_his_turn_opens_nothing(
    wait: Wait, capsys: pytest.CaptureFixture[str], prompt: str
) -> None:
    launched()
    submit("Why is the hub slow?")
    stop()
    wait(181)
    submit(prompt)
    assert not operator_mode.present(SID)
    assert refusal() == operator_mode.MASTER_ASK_REFUSAL
    assert denied(capsys)


@pytest.mark.feature("operator-presence-typed-turn")
@pytest.mark.parametrize("before", ["operator on", "operator off"])
def test_a_sentence_that_mentions_both_phrases_switches_nothing(
    capsys: pytest.CaptureFixture[str], before: str
) -> None:
    launched()
    submit(before)
    capsys.readouterr()
    submit(MENTION)
    out = capsys.readouterr().out
    assert operator_mode.typed_on(SID) is (before == "operator on")
    assert operator_mode.ON_NOTICE not in out
    assert operator_mode.OFF_NOTICE not in out
    submit("operator off")
    assert not operator_mode.typed_on(SID)
    assert not operator_mode.present(SID)


@pytest.mark.feature("operator-presence-typed-turn")
@pytest.mark.parametrize(
    ("typed", "pasted", "word"),
    [
        ("operator off", "operator on", "off"),
        ("operator on", "operator off", ""),
        ("read this", "operator on and operator off", ""),
        ("read this", "operator off", "off"),
        ("read this", "operator on", ""),
    ],
)
def test_a_paste_never_turns_a_typed_switch_around(typed: str, pasted: str, word: str) -> None:
    prompt = f'{typed}\n<pasted_content id="a1">\n{pasted}\n</pasted_content id="a1">'
    assert operator_mode.switch(prompt) == word


@pytest.mark.feature("operator-presence-typed-turn")
def test_a_failed_save_of_his_words_still_marks_him_present(monkeypatch: pytest.MonkeyPatch) -> None:
    launched()
    logged = Mock()
    monkeypatch.setattr(operator_words, "log", logged)
    monkeypatch.setattr(operator_words, "record", Mock(side_effect=sqlite3.OperationalError("database is locked")))
    submit(delivery.marked("Why is the hub slow?"))
    assert not operator_mode.present(SID)
    logged.assert_not_called()
    submit("Why is the hub slow?")
    assert operator_mode.present(SID)
    assert refusal() == ""
    logged.assert_called_once_with("operator words not recorded", {"error": "database is locked"})


@pytest.mark.feature("operator-presence-typed-turn")
def test_a_failed_save_never_turns_the_launch_prompt_into_his(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operator_words, "record", Mock(side_effect=sqlite3.OperationalError("database is locked")))
    launched()
    assert not operator_mode.present(SID)


@pytest.mark.feature("operator-presence-typed-turn")
@pytest.mark.parametrize(("source", "counts"), [("clear", True), ("startup", False), ("resume", False)])
def test_only_a_clear_makes_the_first_prompt_of_a_session_his(
    monkeypatch: pytest.MonkeyPatch, source: str, counts: bool
) -> None:
    monkeypatch.setattr("hooks.lifecycle.guard.session_event", Mock())
    monkeypatch.setattr(hook_manager, "_run_start_conditions", Mock(side_effect=RuntimeError("started")))
    with pytest.raises(RuntimeError, match="started"):
        hook_manager.on_session_start({"session_id": SID, "source": source})
    assert operator_words.nobodys("Why is the hub slow?", NAME, SID) is not counts
    submit("Why is the hub slow?")
    assert operator_mode.present(SID) is counts
    assert (refusal() == "") is counts


@pytest.mark.feature("operator-presence-typed-turn")
@pytest.mark.parametrize("error", [LedgerRefused, LedgerUnreachable])
def test_a_ledger_that_takes_no_question_gives_the_plain_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: type[Exception]
) -> None:
    from scripts.gates import log

    ledger = Mock()
    ledger.question.side_effect = error("ledger demo refused: agents ask the front door")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    launched()
    payload = {**asked(), "tool_use_id": "ask-1", "transcript_path": str(tmp_path / "pane.jsonl")}
    call = {"type": "tool_use", "id": "ask-1", "name": "AskUserQuestion", "input": payload["tool_input"]}
    record = {
        "type": "assistant",
        "sessionId": SID,
        "isSidechain": False,
        "message": {"role": "assistant", "content": [call]},
    }
    Path(payload["transcript_path"]).write_text(json.dumps(record) + "\n")
    assert refusal(payload) == operator_mode.MASTER_ASK_REFUSAL
    [row] = [row for row in log.recent("demo", None) if row["gate"] == "question"]
    assert row["kind"] == "deny"
    assert row["reason"] == (
        "not moved: the operator typed never since his last turn ended, and the ledger took no question: "
        "ledger demo refused: agents ask the front door"
    )


@pytest.mark.feature("operator-presence-typed-turn")
@pytest.mark.parametrize("words", ["operator on", "Why is the hub slow?"])
def test_the_question_tool_shuts_ten_minutes_after_he_typed(wait: Wait, words: str) -> None:
    launched()
    submit(words)
    wait(590)
    assert refusal() == ""
    wait(11)
    assert refusal() == operator_mode.MASTER_ASK_REFUSAL
    assert operator_mode.present(SID)


@pytest.mark.feature("operator-presence-typed-turn")
def test_the_permission_prompt_shuts_ten_minutes_after_an_ordinary_prompt(
    wait: Wait, capsys: pytest.CaptureFixture[str]
) -> None:
    launched()
    submit("Why is the hub slow?")
    wait(601)
    assert denied(capsys)


@pytest.mark.feature("operator-presence-typed-turn")
@pytest.mark.parametrize("ending", ["operator off", "startup"])
def test_operator_off_and_a_restart_close_his_turn_at_once(ending: str) -> None:
    launched()
    submit("Why is the hub slow?")
    if ending == "startup":
        operator_mode.reset({"session_id": SID, "source": ending})
    else:
        submit(ending)
    assert not operator_mode.present(SID)
    assert refusal() == operator_mode.MASTER_ASK_REFUSAL
