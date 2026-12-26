import logging
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.context import master_checkpoints as capture
from hooks.context import master_coding
from scripts.swarm import checkpoints


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(checkpoints, "SWARM_HOME", tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    return tmp_path


@pytest.mark.feature("master-interaction-checkpoints")
def test_pinned_identity_precedes_environment_and_empty_identity_is_a_string(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    master_coding.record_seat("session", "pinned", "master@000001-1001")
    assert capture.slug_for("session") == "pinned"
    assert capture.slug_for("unbound") == "sw"
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "worker")
    assert capture.slug_for("unbound") == ""
    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    monkeypatch.setattr(master_coding, "is_master", lambda _: True)
    assert capture.slug_for("unbound") == ""


@pytest.mark.feature("master-interaction-checkpoints")
def test_missing_identity_or_words_never_creates_a_checkpoint(home: Path) -> None:
    for payload in ({}, {"prompt": "words"}, {"session_id": "s"}, {"session_id": "s", "prompt": ""}):
        capture.prompt(payload, True)
        capture.stop(payload)
    assert list(home.rglob("*.md")) == []


@pytest.mark.feature("master-interaction-checkpoints")
def test_prompt_without_transcript_keeps_an_empty_association_and_stop_without_answer_completes_it(home: Path) -> None:
    capture.prompt({"session_id": "s", "prompt": "operator"}, True)
    turn = checkpoints.pending("sw", "s")
    assert turn is not None and turn.transcript == "" and turn.offset == 0
    capture.stop({"session_id": "s"})
    assert checkpoints.pending("sw", "s") is None
    assert (checkpoints.directory("sw") / turn.record).read_bytes().decode().endswith("\n## Master\n\n")


@pytest.mark.feature("master-interaction-checkpoints")
def test_capture_uses_strict_secret_scanning_on_both_words_and_answer(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan = Mock(return_value=[])
    monkeypatch.setattr(capture, "scan", scan)
    capture.prompt({"session_id": "s", "prompt": "operator"}, True)
    capture.stop({"session_id": "s", "last_assistant_message": "master"})
    assert scan.call_args_list[0].args == ("operator",)
    assert scan.call_args_list[1].args == ("master",)
    assert all(call.kwargs == {"mode": "strict"} for call in scan.call_args_list)


@pytest.mark.parametrize(
    ("entry", "answer"),
    [
        ({"type": "assistant"}, ""),
        ({"type": "assistant.message"}, None),
        ({"type": "event_msg"}, None),
        ({"type": "response_item"}, None),
        ({"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}, ""),
        ({"type": "assistant.message", "data": {"toolRequests": [{}]}}, None),
        ({"type": "assistant.message", "data": {"content": "beside", "toolRequests": [{}]}}, "beside"),
        (
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "beside"}, {"type": "tool_use"}]}},
            "beside",
        ),
        ({"type": "event_msg", "payload": {"type": "token_count", "last_agent_message": "stale"}}, None),
        (
            {"type": "response_item", "payload": {"role": "user", "content": [{"type": "text", "text": "user words"}]}},
            None,
        ),
        ({"type": "other", "payload": {"role": "assistant", "content": [{"type": "text", "text": "tool"}]}}, None),
        ({"type": "assistant", "message": {"channel": "analysis"}}, None),
        ({"type": "assistant", "message": {"channel": "commentary"}}, None),
        ({"type": "assistant", "message": {"phase": "analysis"}}, None),
        (
            {
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": "one"}, {"type": "text", "text": "two"}]},
            },
            "one\ntwo",
        ),
    ],
)
@pytest.mark.feature("master-interaction-checkpoints")
def test_final_text_distinguishes_final_answers_from_partial_and_nonfinal_records(
    entry: dict[str, Any], answer: str | None
) -> None:
    assert capture.final_text(entry) == answer


@pytest.mark.feature("master-interaction-checkpoints")
def test_empty_and_malformed_transcripts_return_empty_and_emit_only_a_safe_diagnostic(
    home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    transcript = home / "events.jsonl"
    assert capture.transcript_answer(str(transcript), 0) == ""
    transcript.touch()
    assert capture.transcript_answer(str(transcript), 0) == ""
    transcript.write_bytes(b"not a record\n")
    with caplog.at_level(logging.WARNING):
        assert capture.transcript_answer(str(transcript), 0) == ""
    assert [(row.name, row.getMessage()) for row in caplog.records if row.name == capture.__name__] == [
        (capture.__name__, "checkpoint transcript malformed record")
    ]


@pytest.mark.feature("master-interaction-checkpoints")
def test_capture_uses_the_pinned_swarm_after_environment_changes(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    master_coding.record_seat("s", "pinned", "master@000001-1001")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "worker")
    capture.prompt({"session_id": "s", "prompt": "operator"}, True)
    turn = checkpoints.pending("pinned", "s")
    assert turn is not None
    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    capture.stop({"session_id": "s", "last_assistant_message": "master"})
    assert checkpoints.pending("pinned", "s") is None
    assert (checkpoints.directory("pinned") / turn.record).read_bytes().decode().endswith("\n## Master\nmaster\n")
    assert not checkpoints.directory("sw").exists()
