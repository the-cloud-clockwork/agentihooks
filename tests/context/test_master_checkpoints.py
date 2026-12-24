from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import master_coding
from scripts.swarm import checkpoints


class StopReached(Exception):
    pass


def nothing(*args: object, **kwargs: object) -> None:
    pass


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(checkpoints, "SWARM_HOME", tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "master@1-1")
    monkeypatch.setattr(hook_manager, "_EVENT_STARTED", None)
    monkeypatch.setattr(hook_manager, "_operator_words", lambda _: True)
    for name in (
        "_prompt_secrets",
        "_operator_mode",
        "_master_coding",
        "_prompt_prod_bypass",
        "_prompt_signals",
        "_arm_gate_lifts",
        "_prompt_amygdala",
        "_confirm_inbox",
        "_swarm_heartbeat",
        "_swarm_ledger",
        "_request_trace_flush",
        "_prompt_quota_usage",
        "_prompt_quota_policy",
        "_prompt_claude_md_cap",
        "_prompt_enforcements",
        "_prompt_rules_refresh",
        "_prompt_voice",
        "_prompt_controls",
        "_prompt_broadcasts",
        "_inject_refocus",
        "_inject_ledger_decision",
        "_link_codex_rollout",
    ):
        monkeypatch.setattr(hook_manager, name, nothing)
    monkeypatch.setattr(hook_manager.seat_notes, "inject", nothing)
    monkeypatch.setattr(hook_manager, "_stop_block_for", lambda _: None)

    def reached(_: str) -> dict[str, Any]:
        raise StopReached

    monkeypatch.setattr(hook_manager, "parse_transcript_metrics", reached)
    return tmp_path


def prompt(text: str, session: str = "s", **extra: Any) -> None:
    hook_manager.on_user_prompt_submit({"session_id": session, "prompt": text, **extra})


def stop(text: str | None, session: str = "s", **extra: Any) -> None:
    with pytest.raises(StopReached):
        hook_manager.on_stop(
            {
                "session_id": session,
                "transcript_path": "missing",
                "last_assistant_message": text,
                **extra,
            }
        )


def records(home: Path) -> list[Path]:
    return sorted((home / "sw" / "master" / "checkpoints").glob("*.md"))


@pytest.mark.feature("master-interaction-checkpoints")
def test_prompt_creates_a_dated_record_with_exact_words_and_stop_appends_the_answer(home: Path) -> None:
    words = "Checkpoint: qué cambió?\nKeep this second line."
    prompt(words)
    paths = records(home)
    assert len(paths) == 1
    assert paths[0].name.startswith("20")
    assert words in paths[0].read_text()
    stop("The queue is clear.\nOne release remains.")
    assert records(home) == paths
    assert "The queue is clear.\nOne release remains." in paths[0].read_text()


@pytest.mark.feature("master-interaction-checkpoints")
def test_identical_prompts_are_distinct_turns_and_stop_replay_is_idempotent(home: Path) -> None:
    prompt("checkpoint")
    stop("first answer")
    prompt("checkpoint")
    stop("second answer")
    stop("must not overwrite")
    paths = records(home)
    assert len(paths) == 2
    assert "first answer" in paths[0].read_text()
    assert "second answer" in paths[1].read_text()
    assert all("must not overwrite" not in path.read_text() for path in paths)


@pytest.mark.feature("master-interaction-checkpoints")
def test_automated_turn_cannot_append_to_the_previous_operator_record(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompt("operator turn")
    path = records(home)[0]
    before = path.read_bytes()
    monkeypatch.setattr(hook_manager, "_operator_words", lambda _: False)
    prompt("scheduled delivery")
    stop("automated answer")
    assert records(home) == [path]
    assert path.read_bytes() == before


@pytest.mark.feature("master-interaction-checkpoints")
def test_blocked_stop_keeps_the_operator_turn_pending(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prompt("release status")
    path = records(home)[0]
    monkeypatch.setattr(hook_manager, "_stop_block_for", lambda _: "finish the work")
    with pytest.raises(hook_manager.BlockAction):
        hook_manager.on_stop({"session_id": "s", "last_assistant_message": "unfinished"})
    assert "unfinished" not in path.read_text()
    monkeypatch.setattr(hook_manager, "_stop_block_for", lambda _: None)
    stop("verified answer")
    assert "verified answer" in path.read_text()


@pytest.mark.feature("master-interaction-checkpoints")
def test_sessions_pair_their_own_answers_and_pinned_master_survives_environment_change(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    master_coding.record_seat("old", "sw", "master@1-1")
    prompt("old turn", "old")
    prompt("new turn", "new")
    stop("new answer", "new")
    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    monkeypatch.delenv("AGENTIHOOKS_SWARM_TASK")
    stop("old answer", "old")
    paths = records(home)
    assert "old turn" in paths[0].read_text() and "old answer" in paths[0].read_text()
    assert "new turn" in paths[1].read_text() and "new answer" in paths[1].read_text()


@pytest.mark.feature("master-interaction-checkpoints")
@pytest.mark.parametrize("task", ["t-worker", ""])
def test_workers_and_standalone_sessions_do_not_write_checkpoints(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    task: str,
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", task)
    prompt("typed worker words")
    stop("worker answer")
    assert records(home) == []


@pytest.mark.feature("master-interaction-checkpoints")
def test_capture_and_classification_are_required_even_when_optional_prompt_budget_is_spent(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook_manager.PromptBudget, "run", lambda *args: None)
    prompt("record despite budget")
    assert "record despite budget" in records(home)[0].read_text()


@pytest.mark.feature("master-interaction-checkpoints")
def test_transcript_fallback_reads_only_this_turn_and_keeps_all_final_text_blocks(home: Path) -> None:
    import json

    transcript = home / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "old answer"}]}}) + "\n"
    )
    prompt("current prompt", transcript_path=str(transcript))
    with transcript.open("a") as stream:
        stream.write("malformed\n")
        stream.write(
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "phase": "commentary",
                        "content": [{"type": "output_text", "text": "working"}],
                    },
                }
            )
            + "\n"
        )
        stream.write(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {"type": "thinking", "thinking": "private"},
                            {"type": "text", "text": "first final block"},
                            {"type": "text", "text": "second final block"},
                        ]
                    },
                }
            )
            + "\n"
        )
    stop(None)
    text = records(home)[0].read_text()
    assert "first final block\nsecond final block" in text
    assert "old answer" not in text and "working" not in text and "private" not in text


@pytest.mark.feature("master-interaction-checkpoints")
def test_direct_answer_precedes_transcript_and_empty_turn_does_not_reuse_prior_answer(home: Path) -> None:
    import json

    transcript = home / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "prior answer"}]}}) + "\n"
    )
    prompt("first", transcript_path=str(transcript))
    with transcript.open("a") as stream:
        stream.write(
            json.dumps(
                {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "fallback answer"}}
            )
            + "\n"
        )
    stop("direct answer")
    prompt("no final answer", transcript_path=str(transcript))
    stop(None)
    paths = records(home)
    assert "direct answer" in paths[0].read_text()
    assert "fallback answer" not in paths[0].read_text()
    assert "prior answer" not in paths[1].read_text() and "fallback answer" not in paths[1].read_text()


@pytest.mark.feature("master-interaction-checkpoints")
def test_secret_scan_excludes_prompt_and_answer_before_persistence(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import master_checkpoints

    monkeypatch.setattr(master_checkpoints, "scan", lambda text, **_: ["secret"] if "sensitive" in text else [])
    prompt("sensitive prompt")
    assert records(home) == []
    prompt("safe prompt")
    stop("sensitive answer")
    assert "sensitive" not in records(home)[0].read_text()
    stop("safe answer")
    assert "safe answer" in records(home)[0].read_text()


@pytest.mark.feature("master-interaction-checkpoints")
@pytest.mark.parametrize(
    "event",
    [
        {"type": "assistant.message", "data": {"content": "copilot final answer"}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "phase": "final_answer",
                "content": [{"type": "output_text", "text": "codex final answer"}],
            },
        },
        {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "completion final answer"}},
    ],
)
def test_transcript_fallback_captures_each_supported_harness_final(home: Path, event: dict[str, Any]) -> None:
    import json

    transcript = home / "events.jsonl"
    transcript.touch()
    prompt("operator prompt", transcript_path=str(transcript))
    transcript.write_text(json.dumps(event) + "\n")
    stop(None)
    assert "final answer" in records(home)[0].read_text()


@pytest.mark.feature("master-interaction-checkpoints")
@pytest.mark.parametrize(
    "event",
    [
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "phase": "commentary",
                "content": [{"type": "output_text", "text": "not final"}],
            },
        },
    ],
)
def test_nonfinal_transcript_messages_do_not_become_checkpoint_answers(home: Path, event: dict[str, Any]) -> None:
    import json

    transcript = home / "events.jsonl"
    transcript.touch()
    prompt("operator prompt", transcript_path=str(transcript))
    transcript.write_text(json.dumps(event) + "\n")
    stop(None)
    assert "not final" not in records(home)[0].read_text()


@pytest.mark.feature("master-interaction-checkpoints")
def test_missing_transcript_does_not_prevent_completing_a_checkpoint(home: Path) -> None:
    prompt("operator prompt", transcript_path=str(home / "missing.jsonl"))
    stop(None)
    path = records(home)[0]
    assert "## Master" in path.read_text()
    before = path.read_bytes()
    stop("stale replay")
    assert path.read_bytes() == before


def shown(transcript: Path, *blocks: dict[str, Any]) -> None:
    import json

    with transcript.open("a") as stream:
        for block in blocks:
            stream.write(json.dumps({"type": "assistant", "message": {"content": [block]}}) + "\n")


def said(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


TOOL: dict[str, Any] = {"type": "tool_use", "name": "Bash"}


@pytest.mark.feature("master-interaction-checkpoints")
def test_an_answer_beside_tool_calls_is_kept_when_his_next_message_comes_before_the_turn_ends(home: Path) -> None:
    transcript = home / "transcript.jsonl"
    transcript.touch()
    prompt("is the queue clear?", transcript_path=str(transcript))
    first = records(home)[0]
    assert first.read_text().endswith("## Operator\nis the queue clear?\n")
    shown(transcript, said("Reading the queue."), TOOL, said("The queue is clear."), TOOL)
    shown(transcript, {"type": "thinking", "thinking": "private"})
    prompt("and the release?", transcript_path=str(transcript))
    assert records(home)[0] == first
    assert first.read_text().endswith("## Operator\nis the queue clear?\n\n## Master\nThe queue is clear.\n")
    second = records(home)[1]
    assert "## Master" not in second.read_text()
    shown(transcript, said("The release is out."))
    stop("The release is out.")
    assert second.read_text().endswith("## Operator\nand the release?\n\n## Master\nThe release is out.\n")
    assert "release" not in first.read_text()


@pytest.mark.feature("master-interaction-checkpoints")
def test_an_automated_prompt_in_the_middle_of_a_turn_keeps_the_turn_open_for_its_answer(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = home / "transcript.jsonl"
    transcript.touch()
    prompt("is the queue clear?", transcript_path=str(transcript))
    shown(transcript, said("Reading the queue."), TOOL)
    monkeypatch.setattr(hook_manager, "_operator_words", lambda _: False)
    prompt("scheduled delivery", transcript_path=str(transcript))
    shown(transcript, said("The queue is clear."))
    stop("The queue is clear.")
    paths = records(home)
    assert len(paths) == 1
    assert "scheduled delivery" not in paths[0].read_text()
    assert paths[0].read_text().endswith("## Operator\nis the queue clear?\n\n## Master\nThe queue is clear.\n")


@pytest.mark.feature("master-interaction-checkpoints")
def test_a_credential_shown_in_the_middle_of_a_turn_is_never_stored(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import master_checkpoints

    monkeypatch.setattr(master_checkpoints, "scan", lambda text, **_: ["secret"] if "sensitive" in text else [])
    transcript = home / "transcript.jsonl"
    transcript.touch()
    prompt("first", transcript_path=str(transcript))
    shown(transcript, said("sensitive answer"), TOOL)
    prompt("second", transcript_path=str(transcript))
    assert len(records(home)) == 2
    assert all("sensitive" not in path.read_text() for path in records(home))


@pytest.mark.feature("master-interaction-checkpoints")
def test_an_automated_turn_after_a_withheld_answer_cannot_append_to_his_record(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import master_checkpoints

    monkeypatch.setattr(master_checkpoints, "scan", lambda text, **_: ["secret"] if "sensitive" in text else [])
    transcript = home / "transcript.jsonl"
    transcript.touch()
    prompt("status?", transcript_path=str(transcript))
    shown(transcript, said("sensitive answer"))
    stop("sensitive answer")
    monkeypatch.setattr(hook_manager, "_operator_words", lambda _: False)
    prompt("scheduled delivery", transcript_path=str(transcript))
    shown(transcript, said("cron output"))
    stop("cron output")
    assert len(records(home)) == 1
    assert records(home)[0].read_text().endswith("## Operator\nstatus?\n")


@pytest.mark.feature("master-interaction-checkpoints")
@pytest.mark.parametrize(
    "line",
    [
        "[]",
        '{"type": "assistant", "message": null}',
        '{"type": "assistant", "message": {"content": "plain"}}',
        '{"type": "assistant", "message": {"content": [{"type": "text"}]}}',
        '{"type": "assistant", "message": {"content": [{"type": "text", "text": null}]}}',
    ],
)
def test_a_transcript_line_of_an_unknown_shape_neither_fails_his_prompt_nor_loses_the_answer(
    home: Path, line: str
) -> None:
    transcript = home / "transcript.jsonl"
    transcript.touch()
    prompt("first", transcript_path=str(transcript))
    shown(transcript, said("The queue is clear."), TOOL)
    with transcript.open("a") as stream:
        stream.write(line + "\n")
    prompt("second", transcript_path=str(transcript))
    first, second = records(home)
    assert first.read_text().endswith("## Operator\nfirst\n\n## Master\nThe queue is clear.\n")
    assert second.read_text().endswith("## Operator\nsecond\n")


@pytest.mark.feature("master-interaction-checkpoints")
def test_his_words_are_stored_before_the_answer_to_the_earlier_message_is_read(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import master_checkpoints

    transcript = home / "transcript.jsonl"
    transcript.touch()
    prompt("first", transcript_path=str(transcript))
    seen: list[str] = []

    def read(path: str, offset: int) -> str:
        seen.extend(record.read_text() for record in records(home))
        return ""

    monkeypatch.setattr(master_checkpoints, "transcript_answer", read)
    prompt("second", transcript_path=str(transcript))
    assert len(seen) == 2
    assert seen[1].endswith("## Operator\nsecond\n")


@pytest.mark.feature("master-interaction-checkpoints")
@pytest.mark.parametrize(
    "event",
    [
        {"type": "assistant", "message": {"content": [said("shown beside a tool"), TOOL]}},
        {"type": "assistant.message", "data": {"content": "shown beside a tool", "toolRequests": [{"name": "tool"}]}},
    ],
)
def test_a_turn_that_ends_with_no_closing_text_keeps_the_text_beside_its_tool_call(
    home: Path, event: dict[str, Any]
) -> None:
    import json

    transcript = home / "events.jsonl"
    transcript.touch()
    prompt("operator prompt", transcript_path=str(transcript))
    transcript.write_text(json.dumps(event) + "\n")
    stop("")
    assert records(home)[0].read_text().endswith("\n## Master\nshown beside a tool\n")
