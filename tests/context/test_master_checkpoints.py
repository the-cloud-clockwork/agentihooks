from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import master_coding
from scripts.swarm import runtime


class StopReached(Exception):
    pass


def nothing(*args: object, **kwargs: object) -> None:
    pass


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(runtime, "SWARM_HOME", tmp_path)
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
        "_prompt_ci_manifesto",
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


def stop(text: str, session: str = "s", **extra: Any) -> None:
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
