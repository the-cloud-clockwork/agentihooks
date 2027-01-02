import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks import config, hook_manager
from hooks.context import context_recycle, context_usage, keep_going, master_coding, operator_words, scheduled_prompts
from scripts.codex_context import CodexContext
from scripts.swarm import tick as tick_module
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm.tick import STARTUP_GRACE_MS
from tests.swarm.test_dead_resume import ResumingRuntime, seeded
from tests.swarm.test_tick import tasks

SID = "master-session"
WORK = ("Bash", {"command": "git commit -m x"})
MASTER_ENV = {
    "AGENTIHOOKS_SWARM": "sw",
    "AGENTIHOOKS_SWARM_TASK": "master",
    "AGENTIHOOKS_AGENT_NAME": "master@a1b2c3-0001",
    "AGENTIHOOKS_SWARM_LANE": "master",
}
KEEP = [
    "keep going",
    "keep pushing",
    "Keep Going",
    "KEEP PUSHING mate",
    "fix the hives and keep going until all of it is green",
    "ok keep\n  going",
    "keep on going",
    "keep goin",
    "keep pushin",
    "keep goin'",
    "keep goign",
    "keeep going",
    "no keep going",
    "don't stop, keep going",
    "don't stop keep going",
    "do not hand off keep pushing",
    "not done yet keep going",
    "do not commit and keep going",
    "can you keep going?",
    "fix that keep going",
    "could you please keep pushing?",
    "keep going?",
    "what is red? keep going",
    "keep going until it is green and by the way did the lander push it?",
    "when it is green, keep going, ok?",
    "why did you stop keep going",
    "what are you waiting for keep going?",
    "find out why is it red and keep pushing",
    "everything is green keep going?",
    "do the merge keep pushing",
    "do that keep going",
    "it should work keep going",
    "you did it keep going",
    "turn on the keep going",
    "do this keep going",
    "fix that, this keep going",
    "fix that keep going\nis the release out?",
    "do this keep going\n\nwas that so hard",
    '<pasted_content id="20fe">\nno swarm\n</pasted_content id="20fe">\n\n -- you need to investigate this issue keep going until '
    "you find the reaosn and fix this priobelm in th ledger\n\nwhile you have the window opened, i need the window opened "
    "for kepe going closes after one compact so afetr every compact I must re open the window again.",
    "activate the keep going",
    "it is me keep going",
    "is me keep going?",
    "it is me keep going with the reset, ok?",
    "it is me keep going reset the branch",
    "trust me keep going",
    "whatever it is keep going until it is green, ok?",
    "please do keep going, ok?",
    "do keep going",
    "what is red? keep going",
    "is it red, keep going",
    "I know what it is keep going",
    "keep going is the release out?",
    "if it is red keep going",
    "how about you keep going?",
    "is the build green? if so keep going",
]
HANDOFF = [
    "continue with handoff",
    "continue with the handoff please",
    "do the handoff now",
    "Do The Handoff Now",
    "ok do the hand off right now and be quick",
    "do handoff now",
    "handoff on",
    "HANDOFF ON.",
    "handoff now",
    "hand off now",
    "hand-off now",
    "hand of now",
    "handover now",
    "hanov now",
    "I want you to do the handoff now",
    "you should do the handoff now",
    "can you do the handoff now",
    "I want to do the handoff now",
    "tell inbox6 to wait, do the handoff now",
    "why are you still working do the handoff now",
    "did you hear me do the handoff now",
    "is it done do the handoff now?",
    "do it do the handoff now",
    "do that do the handoff now",
    "the context is full do the handoff now please?",
]
NEITHER = [
    "",
    "how is it going",
    "don't keep going",
    "dont keep going",
    "don’t keep pushing",
    "stop, do not keep pushing",
    "never keep going",
    "no need to keep going",
    "I do not want the masters to keep going",
    "you shouldn't keep going",
    "don't do the handoff now",
    "no handoff now",
    "do not continue with handoff",
    "what does the handoff on the ledger say",
    "is the handoff on?",
    "continue with the handoff fix",
    "tell inbox6 to continue with the handoff for piece C",
    "tell inbox6 to continue with the handoff",
    "tell inbox6 to do the handoff now",
    "ask the two builders to handoff now",
    "I want the slave to do the handoff now",
    "inbox6 should do the handoff now",
    "do the handoff now for inbox6",
    "do the handoff now of the builder",
    "what were we working on the reason WHY I told you we need it the keep going ? so the context was not lose for a reason?",
    "the keep going works now",
    "but the intent was NEVER have masters unbloc for hours this keep going is puntual the idea is to let the masters recycle",
    "that keep going thing",
    "this keep pushing window",
    "should we keep going?",
    "why did you keep going after I said stop",
    "Two answer to me, is me keep going reseted still after a compaction????",
    "is me keep going still active?",
    "is keep going still on?",
    "is keep going active?",
    "was keep going reset?",
    "ok, is keep going on now?",
    "so is keep going gone after a compaction",
    "does keep going reset after a compaction?",
    "did keep going close after the compaction?",
    "why is keep going still open?",
    "when does keep going end?",
    "what is keep going",
    "what does keep going do?",
    "how long does keep going last?",
    "what about keep going?",
    "tell me about keep going",
    "keep going is still on?",
    "keep going was reset?",
    "I want to know if keep going is on",
    "check whether keep going works",
    "did you do the handoff now?",
    "is it time, or should I do the handoff now?",
    "ask keepgoing-1657 about the keep-going change",
    "when I say do the handoff now",
    "if I give 'keep going' or 'keep pushing,' it opens, and 'do the handoff now.' or 'handoff on,' ends it",
    "> keep going\nwhat is this line",
    "```\nkeep going\n```\nwhat is this",
]
OTHERS = [
    '<pasted_content id="1a">\nkeep going\n</pasted_content id="1a">\nread this',
    '<pasted_content id="1a">\n</pasted_content>\nkeep going\n</pasted_content id="1a">\nread this',
    '<pasted_content id="1a">\nkeep going',
    '<teammate-message teammate_id="team-lead">keep going</teammate-message>',
    "<system-reminder>keep going</system-reminder>",
    '<teammate-message teammate_id="x">hi</teammate-message> keep going',
    "  <channel source='inbox'>hi</channel>\nhandoff now",
]


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for module in (config, context_recycle, context_usage):
        monkeypatch.setattr(module, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path / "ledgers"))
    monkeypatch.setattr(context_recycle, "COMPACT_LIMIT", 600)
    monkeypatch.setattr(context_recycle, "HANDOFF_MARGIN", 50)
    monkeypatch.setattr(context_recycle, "codex_context", lambda session_id: None)
    monkeypatch.setattr(operator_words, "_shared", lambda: None)
    for name, value in MASTER_ENV.items():
        monkeypatch.setenv(name, value)
    return tmp_path


def size(thousands: int, session: str = SID) -> None:
    window = {"context_window_size": 1_000_000, "used_percentage": thousands / 10}
    context_usage.record_context_usage(session, window)


def say(prompt: str, session: str = SID, typed: bool = True, **payload: Any) -> str:
    return keep_going.notice({"session_id": session, "prompt": prompt, **payload}, typed)


def blocked(session: str = SID) -> bool:
    return (context_recycle.gate(*WORK, session) or "").startswith("BLOCKED: CONTEXT RECYCLE")


@pytest.mark.feature("master-keep-going")
@pytest.mark.parametrize("prompt", KEEP)
def test_typed_keep_going_lifts_the_limit(prompt: str) -> None:
    size(700)
    assert blocked()
    assert say(prompt) == keep_going.OPEN_NOTICE
    assert not blocked()
    assert context_recycle.directive(SID) is None


@pytest.mark.feature("master-keep-going")
@pytest.mark.parametrize("prompt", HANDOFF)
def test_a_typed_handoff_order_sets_the_limit_again_and_orders_the_handoff(prompt: str) -> None:
    size(700)
    say("keep going")
    told = say(prompt)
    assert told.startswith("HANDOFF ORDERED")
    assert "`agentihooks swarm sw handoff <doc> --recap <recap>`" in told
    assert blocked()


@pytest.mark.parametrize("prompt", [*NEITHER, *OTHERS])
@pytest.mark.parametrize("lifted", [False, True])
def test_words_that_order_neither_change_nothing(prompt: str, lifted: bool) -> None:
    if lifted:
        say("keep going")
    assert say(prompt) == ""
    assert keep_going.held(SID) is lifted


@pytest.mark.parametrize(
    "prompt,word",
    [
        ("keep going. handoff now", "handoff"),
        ("handoff now... no, keep going", "keep"),
        ("don't keep going, do the handoff now", "handoff"),
        ("don't do the handoff now, keep going", "keep"),
        ("don't do the handoff now keep going", "keep"),
        ("keep going until I say do the handoff now", "keep"),
        ('<pasted_content id="1">\nhandoff now\n</pasted_content id="1">\nkeep going', "keep"),
    ],
)
def test_the_last_order_of_a_message_wins(prompt: str, word: str) -> None:
    assert keep_going.order(prompt) == word


def test_the_last_message_wins_over_many() -> None:
    for prompt, lifted in (("keep going", True), ("handoff on", False), ("keep pushing", True), ("ok", True)):
        say(prompt)
        assert keep_going.held(SID) is lifted


@pytest.mark.parametrize("prompt", ["do the handoff now", "handoff on"])
def test_a_handoff_order_far_below_the_limit_still_orders_the_handoff(prompt: str) -> None:
    size(100)
    assert "whatever the size of this session" in say(prompt)
    assert not blocked()


@pytest.mark.feature("master-keep-going")
def test_the_limit_reached_after_keep_going_never_prepares_until_the_handoff_order() -> None:
    size(100)
    say("keep going")
    for thousands in (600, 650, 900):
        size(thousands)
        assert context_recycle.directive(SID) is None
        assert not blocked()
        assert context_recycle.unmarked_overrun(SID, 600) is None
    assert not list((config.AGENTIHOOKS_HOME / "context_usage").glob(f"{SID}.prepare"))
    assert say("handoff on")
    assert blocked()
    assert context_recycle.unmarked_overrun(SID, 600) == 900_000
    assert "CONTEXT RECYCLE" in (context_recycle.directive(SID) or "")


def test_keep_going_after_the_preparation_directive_lifts_the_gate_too() -> None:
    size(600)
    assert "HANDOFF PREPARATION" in (context_recycle.directive(SID) or "")
    say("keep going")
    size(660)
    assert context_recycle.directive(SID) is None
    assert not blocked()


@pytest.mark.parametrize("scheduler", ["CronCreate", "ScheduleWakeup"])
def test_a_scheduled_prompt_never_lifts_the_limit(scheduler: str) -> None:
    scheduled_prompts.record({"session_id": SID, "tool_name": scheduler, "tool_input": {"prompt": "keep going"}})
    payload = {"session_id": SID, "prompt": "keep going"}
    assert keep_going.notice(payload, operator_words.typed(payload)) == ""
    assert not keep_going.held(SID)


@pytest.mark.parametrize(
    "prompt",
    [
        '<channel source="inbox" item_id="1">keep going</channel>',
        "<task-notification>keep going</task-notification>",
        "<agent-message from='x'>keep going</agent-message>",
        "Another Claude session sent a message: keep going",
    ],
)
def test_a_delivery_never_lifts_the_limit_and_the_typed_phrase_after_it_does(prompt: str) -> None:
    opening = {"session_id": SID, "prompt": "You are master. He typed: keep going"}
    assert keep_going.notice(opening, operator_words.typed(opening)) == ""
    delivery = {"session_id": SID, "prompt": prompt}
    assert keep_going.notice(delivery, operator_words.typed(delivery)) == ""
    assert not keep_going.held(SID)
    typed = {"session_id": SID, "prompt": "keep going"}
    assert keep_going.notice(typed, operator_words.typed(typed)) == keep_going.OPEN_NOTICE


def test_text_nobody_typed_and_the_prompt_of_a_sub_agent_never_change_the_limit() -> None:
    assert say("keep going", typed=False) == ""
    assert say("keep going", agent_id="child") == ""
    assert say("keep going", session="") == ""
    assert not keep_going.held(SID)
    say("keep going")
    assert say("handoff now", typed=False) == ""
    assert say("handoff now", agent_id="child") == ""
    assert keep_going.held(SID)


@pytest.mark.feature("master-keep-going")
def test_the_sub_agents_of_a_lifted_session_work_past_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import swarm_gates

    monkeypatch.setattr(swarm_gates, "GATES", (("context recycle gate", swarm_gates._recycle),))
    size(700)
    assert swarm_gates.pretool(*WORK, SID)
    say("keep going")
    assert swarm_gates.pretool(*WORK, SID) is None
    assert context_recycle.directive(SID, agent_id="child") is None


@pytest.mark.feature("master-keep-going")
def test_a_successor_and_every_other_session_keep_their_limit() -> None:
    say("keep going")
    for session in ("successor", "master-session-2"):
        size(700, session)
        assert blocked(session)
        assert "CONTEXT RECYCLE" in (context_recycle.directive(session) or "")


@pytest.mark.parametrize("task,name", [("t1", "engineer@a1b2c3-0002"), ("slave", "slave@a1b2c3-0001")])
def test_no_other_seat_can_lift_its_limit(monkeypatch: pytest.MonkeyPatch, task: str, name: str) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", task)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    assert say("keep going") == ""
    assert not keep_going.held(SID)


def test_a_master_seated_by_hand_is_told_to_hand_off_in_its_own_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in MASTER_ENV:
        monkeypatch.delenv(name)
    assert say("keep going") == ""
    master_coding.record_seat(SID, "other", "master@d4e5f6-0001")
    assert say("keep going") == keep_going.OPEN_NOTICE
    assert "agentihooks swarm other handoff" in say("handoff now")


class Started(Exception):
    pass


@pytest.fixture
def transcript(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The master's own transcript, in the shape Claude Code writes it, and a session start that ends after its state."""
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(hook_manager, "_inject_refocus", Mock())
    monkeypatch.setattr("hooks.lifecycle.guard.session_event", Mock())
    monkeypatch.setattr("hooks.context.operator_mode.reset", Mock())
    monkeypatch.setattr(hook_manager, "_run_start_conditions", Mock(side_effect=Started))
    path = tmp_path / "project" / f"{SID}.jsonl"
    path.parent.mkdir()
    path.write_text(json.dumps({"type": "user", "message": {"content": "work"}}) + "\n")
    return path


def start(path: Path | None, source: str = "compact", **payload: Any) -> None:
    given = {"session_id": SID, "source": source, **payload}
    if path:
        given["transcript_path"] = str(path)
    with pytest.raises(Started):
        hook_manager.on_session_start(given)


def boundary(path: Path, **fields: Any) -> None:
    with path.open("a") as target:
        target.write(
            json.dumps({"type": "system", "subtype": "compact_boundary", "isSidechain": False, **fields}) + "\n"
        )


def prompted(monkeypatch: pytest.MonkeyPatch, prompt: str, typed: bool = True, **payload: Any) -> str:
    shown = Mock()
    monkeypatch.setattr("hooks.common.inject_context", shown)
    keep_going.tell({"session_id": SID, "prompt": prompt, **payload}, typed)
    return shown.call_args.args[0] if shown.called else ""


@pytest.mark.feature("master-keep-going")
def test_the_first_compaction_closes_the_window_and_tells_the_master_once(transcript: Path) -> None:
    size(700)
    say("keep going")
    start(transcript)
    boundary(transcript)
    told = context_recycle.directive(SID) or ""
    assert told.startswith("KEEP GOING HAS ENDED")
    assert "only the operator can open it again" in told
    assert "sub agents" in told and "650k" in told
    assert "\n" not in told
    assert not keep_going.held(SID)
    assert context_recycle.directive(SID) is None
    size(660)
    assert blocked()


@pytest.mark.feature("master-keep-going")
def test_the_preparation_told_before_the_window_comes_again_after_it(transcript: Path) -> None:
    size(600)
    assert "HANDOFF PREPARATION" in (context_recycle.directive(SID) or "")
    say("keep going")
    size(700)
    start(transcript)
    boundary(transcript)
    context_recycle.directive(SID)
    size(100)
    assert context_recycle.directive(SID) is None
    size(600)
    assert "HANDOFF PREPARATION" in (context_recycle.directive(SID) or "")
    size(650)
    assert "CONTEXT RECYCLE" in (context_recycle.directive(SID) or "")


def test_a_size_read_before_the_compaction_freezes_nobody_after_it(transcript: Path) -> None:
    size(770)
    say("keep going")
    start(transcript)
    boundary(transcript)
    context_recycle.directive(SID)
    assert not blocked()
    size(25)
    assert not blocked()


@pytest.mark.feature("master-keep-going")
def test_the_compaction_of_a_sub_agent_leaves_the_window_open(transcript: Path) -> None:
    size(700)
    say("keep going")
    start(transcript)
    assert context_recycle.directive(SID, agent_id="child") is None
    assert context_recycle.directive(SID) is None
    assert keep_going.held(SID)
    boundary(transcript, isSidechain=True)
    start(transcript)
    boundary(transcript, agentId="child")
    boundary(transcript, isSidechain=True)
    assert context_recycle.directive(SID) is None
    start(transcript, agent_id="child")
    start(transcript.with_name("agent-child.jsonl"))
    boundary(transcript)
    assert context_recycle.directive(SID) is None
    assert keep_going.held(SID)


def test_a_sub_agent_that_compacts_right_after_its_master_does_not_hide_it(transcript: Path) -> None:
    say("keep going")
    start(transcript)
    boundary(transcript)
    start(transcript)
    assert context_recycle.directive(SID, agent_id="child") is None
    assert (context_recycle.directive(SID) or "").startswith("KEEP GOING HAS ENDED")


def test_a_boundary_older_than_the_event_or_only_quoted_closes_nothing(transcript: Path) -> None:
    boundary(transcript)
    say("keep going")
    start(transcript)
    with transcript.open("a") as target:
        target.write('{"type": "user", "message": {"content": "compact_boundary"}}\nbroken compact_boundary\n')
    assert context_recycle.directive(SID) is None
    assert keep_going.held(SID)


@pytest.mark.feature("master-keep-going")
def test_an_unreadable_line_before_a_boundary_is_logged_and_does_not_hide_it(
    transcript: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logged = Mock()
    monkeypatch.setattr("hooks.common.log", logged)
    say("keep going")
    start(transcript)
    with transcript.open("a") as target:
        target.write("private words compact_boundary\n")
    boundary(transcript)
    assert (context_recycle.directive(SID) or "").startswith("KEEP GOING HAS ENDED")
    assert not keep_going.held(SID)
    logged.assert_any_call(
        "keep going transcript line unreadable", {"error": "Expecting value: line 1 column 1 (char 0)"}
    )


@pytest.mark.parametrize("source", ["resume", "startup", None])
def test_a_restart_that_is_no_compaction_keeps_the_window_open(transcript: Path, source: str) -> None:
    say("keep going")
    start(transcript, source)
    boundary(transcript)
    assert context_recycle.directive(SID) is None
    assert keep_going.held(SID)


@pytest.mark.feature("master-keep-going")
def test_after_a_compaction_only_his_typed_phrase_opens_the_window_again(
    transcript: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    say("keep going")
    for prompt, typed in (("go on", True), ("keep going", False)):
        start(transcript)
        boundary(transcript)
        assert prompted(monkeypatch, prompt, typed).startswith("KEEP GOING HAS ENDED")
        assert not keep_going.held(SID)
        say("keep going")
    start(transcript)
    boundary(transcript)
    assert prompted(monkeypatch, "keep going") == keep_going.OPEN_NOTICE
    assert context_recycle.directive(SID) is None
    assert keep_going.held(SID)
    start(transcript)
    boundary(transcript)
    assert (context_recycle.directive(SID) or "").startswith("KEEP GOING HAS ENDED")


def test_a_handoff_order_before_the_compaction_ends_the_window_for_good(transcript: Path) -> None:
    say("keep going")
    start(transcript)
    boundary(transcript)
    assert say("handoff now").startswith("HANDOFF ORDERED")
    assert context_recycle.directive(SID) is None
    assert not keep_going.held(SID)


def test_a_compaction_with_no_window_open_leaves_no_trace(transcript: Path) -> None:
    start(transcript)
    boundary(transcript)
    assert context_recycle.directive(SID) is None
    say("keep going")
    assert context_recycle.directive(SID) is None
    assert keep_going.held(SID)


@pytest.mark.feature("master-grace-compaction-withdrawal")
def test_a_real_compaction_tells_the_master_a_held_handoff_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import operator_grace

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    path = tmp_path / f"{SID}.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"content": "work"}}) + "\n")
    keep_going.grace_note({"session_id": SID, "source": "compact", "transcript_path": str(path)})
    boundary(path)
    told = Mock(return_value="the handoff asked for the context limit is withdrawn: you stay")
    monkeypatch.setattr(operator_grace, "note_compaction", told)
    assert context_recycle._grace_withdrawal(SID, "sw", None, dict(os.environ)) == told.return_value
    assert told.call_args.args[:2] == ("sw", "master@a1b2c3-0001")
    told.reset_mock()
    assert context_recycle._grace_withdrawal(SID, "sw", None, dict(os.environ)) is None
    told.assert_not_called()


@pytest.mark.feature("master-grace-compaction-withdrawal")
def test_a_sub_agents_compaction_does_not_touch_the_held_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import operator_grace

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    path = tmp_path / f"{SID}.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"content": "work"}}) + "\n")
    keep_going.grace_note({"session_id": SID, "source": "compact", "transcript_path": str(path)})
    boundary(path, agentId="child")
    told = Mock()
    monkeypatch.setattr(operator_grace, "note_compaction", told)
    assert context_recycle._grace_withdrawal(SID, "sw", None, dict(os.environ)) is None
    told.assert_not_called()


@pytest.mark.parametrize("target,given", [("codex", True), ("claude", False)])
def test_without_a_claude_transcript_the_event_alone_closes_the_window(
    transcript: Path, monkeypatch: pytest.MonkeyPatch, target: str, given: bool
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    say("keep going")
    start(transcript if given else None)
    assert (context_recycle.directive(SID) or "").startswith("KEEP GOING HAS ENDED")


def test_a_damaged_note_closes_the_window_and_an_unreadable_one_hides_no_order(
    transcript: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    say("keep going")
    start(transcript)
    (home / "keep_going" / f"{SID}.compacted").write_text("not json")
    assert (context_recycle.directive(SID) or "").startswith("KEEP GOING HAS ENDED")
    say("keep going")
    start(transcript)
    is_file = Path.is_file

    def unreadable(path: Path) -> bool:
        if path.suffix == ".compacted":
            raise PermissionError("closed")
        return is_file(path)

    monkeypatch.setattr(Path, "is_file", unreadable)
    assert prompted(monkeypatch, "handoff now").startswith("HANDOFF ORDERED")
    assert not keep_going.held(SID)


def test_a_compaction_that_cannot_be_noted_is_logged_and_ends_no_hook(
    transcript: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logged = Mock()
    monkeypatch.setattr("hooks.common.log", logged)
    say("keep going")
    monkeypatch.setattr(Path, "write_text", Mock(side_effect=OSError("full")))
    start(transcript)
    logged.assert_any_call("keep going compaction note failed", {"error": "full"})
    logged.assert_any_call("keep going grace note failed", {"error": "full"})


def test_the_limit_is_lifted_and_set_again_without_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Mock(side_effect=RuntimeError("no redis"))
    monkeypatch.setattr("scripts.swarm.store.redis_client", client)
    monkeypatch.setattr("scripts.swarm.hook_redis.client", client)
    size(700)
    assert say("keep going")
    assert not blocked()
    assert say("handoff now")
    assert blocked()
    client.assert_not_called()


@pytest.mark.feature("master-keep-going")
def test_a_nearly_full_model_window_is_told_once_and_blocks_nothing() -> None:
    say("keep going")
    size(950)
    assert context_recycle.directive(SID) is None
    size(960)
    told = context_recycle.directive(SID) or ""
    assert told == "MODEL WINDOW: 4.0 percent of this model's own context window is left. Nothing is blocked."
    assert context_recycle.directive(SID) is None
    assert not blocked()
    size(200)
    assert context_recycle.directive(SID) is None
    size(970)
    assert "3.0 percent" in (context_recycle.directive(SID) or "")


@pytest.mark.parametrize("window,warned", [(1_000_000, True), (2_000_000, False), (0, False)])
def test_a_codex_master_is_told_by_the_window_of_its_rollout(
    monkeypatch: pytest.MonkeyPatch, window: int, warned: bool
) -> None:
    monkeypatch.setattr(context_recycle, "codex_context", lambda session_id: CodexContext(970_000, window))
    say("keep going")
    assert bool(context_recycle.directive(SID)) is warned
    assert not blocked()


@pytest.mark.feature("master-keep-going")
def test_the_tick_resumes_a_lifted_master_past_the_limit_and_replaces_it_after_the_handoff_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import dead_resume, launch_check
    from scripts.tick import engine
    from tests.store_double import StoreDouble

    monkeypatch.setattr(engine, "resting", lambda ordered, cadence: frozenset())
    monkeypatch.setattr(launch_check, "begin", lambda *args, **kwargs: None)
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, compact_limit=600))
    ledger, runtime = tasks(("t1", "eng")), ResumingRuntime()
    seeded(store, ledger, runtime)
    master = next(agent for agent in store.agents("sw") if agent.lane == "master")
    master = replace(master, conversation_id=SID, profile="master")
    store.put_agent("sw", master)
    runtime.live.discard(master.name)
    size(700)
    assert dead_resume._reason(store, "sw", master) == "the conversation reached its compact limit"
    say("keep going")
    actions = tick_module.tick("sw", store, ledger, runtime, STARTUP_GRACE_MS + 2)
    assert [agent.name for agent in runtime.resumed] == [master.name], actions
    say("handoff on")
    assert dead_resume._reason(store, "sw", master) == "the conversation reached its compact limit"


@pytest.mark.feature("master-keep-going")
def test_every_typed_prompt_reaches_the_order_outside_the_prompt_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    shown = Mock()
    monkeypatch.setattr("hooks.common.inject_context", shown)
    monkeypatch.setattr(hook_manager, "_prompt_secrets", Mock())
    monkeypatch.setattr(hook_manager, "_operator_words", Mock(return_value=True))
    monkeypatch.setattr(hook_manager.master_checkpoints, "prompt", Mock())
    hook_manager._prompt_steps(Mock(), {"session_id": SID, "prompt": "keep going"}, SID)
    shown.assert_called_once_with(keep_going.OPEN_NOTICE, also_log=False, skip_compression=True, kind="alert")
    assert keep_going.held(SID)


def test_a_state_that_cannot_be_read_leaves_the_session_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import swarm_gates

    monkeypatch.setattr(swarm_gates, "GATES", (("context recycle gate", swarm_gates._recycle),))
    size(700)
    say("keep going")
    monkeypatch.setattr(keep_going, "_path", lambda _: Mock(is_file=Mock(side_effect=PermissionError("closed"))))
    assert "CONTEXT RECYCLE" in (swarm_gates.pretool(*WORK, SID) or "")


def test_a_handoff_order_is_read_before_a_checkpoint_that_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    say("keep going")
    monkeypatch.setattr(hook_manager, "_prompt_secrets", Mock())
    monkeypatch.setattr(hook_manager, "_operator_words", Mock(return_value=True))
    monkeypatch.setattr(hook_manager.master_checkpoints, "prompt", Mock(side_effect=OSError("locked")))
    with pytest.raises(OSError, match="locked"):
        hook_manager._prompt_steps(Mock(), {"session_id": SID, "prompt": "handoff on"}, SID)
    assert not keep_going.held(SID)


def test_windows_skips_the_order_and_a_failure_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    logged = Mock()
    monkeypatch.setattr("hooks.common.log", logged)
    monkeypatch.setattr(keep_going, "notice", Mock(side_effect=RuntimeError("boom")))
    keep_going.tell({"session_id": SID, "prompt": "keep going"}, True)
    logged.assert_called_once_with("keep going failed", {"error": "boom"})
    monkeypatch.setattr(keep_going.sys, "platform", "win32")
    keep_going.tell({"session_id": SID, "prompt": "keep going"}, True)
    logged.assert_called_once()
