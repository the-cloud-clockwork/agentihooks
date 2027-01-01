import json
from pathlib import Path
from typing import Any

import pytest

from hooks.context import context_recycle as recycle
from hooks.context import swarm_gates
from hooks.targets import normalizer

pytestmark = pytest.mark.unit

LIMIT_TEXT = (
    "BLOCKED: This session is at its limit. Stop now and give your parent what you have, "
    "keeping confirmed and open points separate."
)
SEAT_TEXT = "BLOCKED: Only the main conversation hands over the seat."
COMMANDS = (
    "agentihooks swarm probe handoff /tmp/probe.md",
    "agentihooks swarm probe confirm-handoff transfer --next read",
    "agentihooks swarm probe leave",
    "agentihooks swarm probe learned 'confirmed observation because evidence'",
    "agentihooks quick handoff",
    "agentihooks api --slug probe --as engineer leave",
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(recycle, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(recycle, "COMPACT_LIMIT", 600)
    monkeypatch.setattr(recycle, "HANDOFF_MARGIN", 50)
    monkeypatch.setattr(recycle, "_limit", lambda session: 600)
    monkeypatch.setattr(recycle, "_swarm_of", lambda env, session: "probe")
    monkeypatch.setattr(recycle, "_quick", lambda env: None)
    monkeypatch.setattr(recycle, "used_tokens", lambda session: 700_000)
    monkeypatch.setattr(recycle.keep_going, "held", lambda session: False)
    monkeypatch.setattr(recycle, "_answers_him", lambda *args: False)
    monkeypatch.setattr(swarm_gates, "MAIN_GATES", ())
    monkeypatch.setattr(swarm_gates, "GATES", (("context recycle gate", swarm_gates._recycle),))


@pytest.mark.parametrize("caller", ["", "helper"], ids=["main", "child"])
@pytest.mark.feature("sub-agent-seat-main-only")
def test_limit_text_belongs_to_the_caller(caller: str) -> None:
    blocked = swarm_gates.pretool("Bash", {"command": "git commit -m work"}, "probe-session", caller)
    if caller:
        assert blocked == LIMIT_TEXT
        assert not any(word in blocked.lower() for word in ("handoff", "recap", "lesson"))
    else:
        assert blocked and "agentihooks swarm probe handoff" in blocked


@pytest.mark.parametrize("tokens", [100, 700_000], ids=["below", "above"])
@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.feature("sub-agent-seat-main-only")
def test_only_the_main_conversation_may_run_seat_commands(
    monkeypatch: pytest.MonkeyPatch, tokens: int, command: str
) -> None:
    monkeypatch.setattr(recycle, "used_tokens", lambda session: tokens)
    assert swarm_gates.pretool("Bash", {"command": command}, "probe-session", "helper") == SEAT_TEXT
    if tokens == 100:
        assert swarm_gates.pretool("Bash", {"command": command}, "probe-session") is None


@pytest.mark.parametrize(
    "command",
    [
        "true && agentihooks quick handoff",
        "env FLAG=value agentihooks swarm probe learned observation",
        "command agentihooks swarm probe handoff /tmp/probe.md",
        "agentihooks swarm probe handoff /tmp/probe.md; true",
        "true\nagentihooks api --slug probe --as engineer leave",
        "/home/worker/.local/bin/agentihooks quick handoff",
        "bash -lc 'agentihooks quick handoff'",
    ],
)
@pytest.mark.feature("sub-agent-seat-main-only")
def test_a_shell_wrapper_does_not_give_a_child_the_seat(monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    monkeypatch.setattr(recycle, "used_tokens", lambda session: 100)
    assert swarm_gates.pretool("Bash", {"command": command}, "probe-session", "helper") == SEAT_TEXT


@pytest.mark.parametrize("tool", ["Write", "Edit", "Bash"])
@pytest.mark.feature("sub-agent-seat-main-only")
def test_a_child_cannot_prepare_a_seat_document_at_the_limit(tool: str, tmp_path: Path) -> None:
    fields = {"file_path": str(tmp_path / "scratchpad" / "handoff.md"), "command": "echo work"}
    assert recycle.gate(tool, fields, "probe-session", agent_id="helper") == LIMIT_TEXT


@pytest.mark.feature("sub-agent-seat-main-only")
def test_a_child_keeps_the_existing_read_exception() -> None:
    assert swarm_gates.pretool("Read", {"file_path": "/repo/code.py"}, "probe-session", "helper") is None
    assert swarm_gates.pretool("Bash", {"command": "git status"}, "probe-session", "helper") is None


@pytest.mark.parametrize("expert", [False, True])
@pytest.mark.feature("sub-agent-seat-main-only")
def test_a_quick_child_at_the_limit_returns_only_to_its_parent(monkeypatch: pytest.MonkeyPatch, expert: bool) -> None:
    monkeypatch.setattr(recycle, "_swarm_of", lambda env, session: "")
    monkeypatch.setattr(recycle, "_quick", lambda env: object())
    monkeypatch.setattr(recycle, "_expert", lambda env: expert)
    assert swarm_gates.pretool("Bash", {"command": "git commit -m work"}, "probe-session", "helper") == LIMIT_TEXT


@pytest.mark.feature("sub-agent-seat-main-only")
def test_a_main_handoff_still_reaches_document_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recycle, "_handoff_refusal", lambda *args: None)
    assert swarm_gates.pretool("Bash", {"command": COMMANDS[0]}, "probe-session") is None


@pytest.mark.parametrize(
    "parent", [{"parent_thread_id": "parent"}, {"source": {"subagent": {"thread_spawn": {"depth": 1}}}}]
)
@pytest.mark.feature("sub-agent-seat-main-only")
def test_codex_without_agent_id_identifies_its_child_from_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, parent: dict[str, Any]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    record = tmp_path / "rollout.jsonl"
    record.write_text(json.dumps({"type": "session_meta", "payload": {"id": "child", **parent}}) + "\n")
    monkeypatch.setattr(normalizer, "codex_rollout_path", lambda session: str(record))
    payload = normalizer.normalize_payload({"session_id": "child", "hook_event_name": "PreToolUse"})
    assert payload.get("agent_id") == "child"
    assert payload["session_id"] == "child"
    assert swarm_gates.pretool("Bash", {"command": COMMANDS[0]}, "child", payload.get("agent_id", "")) == SEAT_TEXT


@pytest.mark.parametrize("metadata", [{"source": "cli"}, {}, {"source": None}])
@pytest.mark.feature("sub-agent-seat-main-only")
def test_codex_main_metadata_does_not_make_a_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, metadata: dict[str, Any]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    record = tmp_path / "rollout.jsonl"
    record.write_text(json.dumps({"type": "session_meta", "payload": metadata}) + "\n")
    monkeypatch.setattr(normalizer, "codex_rollout_path", lambda session: str(record))
    assert not normalizer.normalize_payload({"session_id": "main"}).get("agent_id")


@pytest.mark.parametrize("body", ["", "not json", '{"type":"session_meta","payload":null}', "[]"])
@pytest.mark.feature("sub-agent-seat-main-only")
def test_unreadable_codex_metadata_preserves_the_hook(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    record = tmp_path / "rollout.jsonl"
    record.write_text(body)
    monkeypatch.setattr(normalizer, "codex_rollout_path", lambda session: str(record))
    assert not normalizer.normalize_payload({"session_id": "main"}).get("agent_id")
    assert normalizer.normalize_payload({"session_id": "child", "agent_id": "given"})["agent_id"] == "given"


@pytest.mark.feature("sub-agent-seat-main-only")
def test_the_fresh_check_is_registered_and_passes() -> None:
    from scripts.feature_checks import sub_agent_seat
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["sub-agent-seat"] is sub_agent_seat.check
    assert sub_agent_seat.check() is True


@pytest.mark.parametrize("broken", ["all-pass", "all-refused", "identity-lost"])
@pytest.mark.feature("sub-agent-seat-main-only")
def test_the_fresh_check_detects_a_broken_caller_contract(monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    from scripts.feature_checks import sub_agent_seat

    if broken == "identity-lost":
        monkeypatch.setattr(normalizer, "normalize_payload", lambda payload: payload)
    else:
        monkeypatch.setattr(swarm_gates, "pretool", lambda *args, **kwargs: None if broken == "all-pass" else SEAT_TEXT)
    assert sub_agent_seat.check() is False
