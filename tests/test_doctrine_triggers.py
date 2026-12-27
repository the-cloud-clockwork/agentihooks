"""A sidecar trigger tells a section's digest on the first matching tool call of a session, and again after compaction."""

import json
from pathlib import Path
from typing import Any

import pytest

from hooks.context import enforcement

pytestmark = pytest.mark.unit

SECTION = "CI-MANIFESTO#2.1"
HOMES = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "copilot": "COPILOT_HOME"}


def _home(root: Path, triggers: list[str], digest: str = "Fix in a worktree.", body: str = "") -> Path:
    section = {"digest": digest, "triggers": triggers, "enforcements": [], "assets": {}}
    quiet = {"digest": "Never told.", "triggers": [], "enforcements": [], "assets": {}}
    docs = [
        {
            "id": SECTION,
            "group": "CI-MANIFESTO",
            "description": "2.1",
            "place": "demand",
            "file": "doctrine/docs/000.md",
        }
    ]
    record = {
        "home": str(root),
        "docs": docs if body else [],
        "sidecar": {"sections": {SECTION: section, "rule/quiet": quiet}},
    }
    (root / "doctrine" / "docs").mkdir(parents=True)
    (root / "doctrine" / "index.json").write_text(json.dumps(record))
    if body:
        (root / "doctrine" / "docs" / "000.md").write_text(body)
    return root


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("store", "counter", "delivery"):
        monkeypatch.setattr(enforcement, f"_{name}_path", lambda name=name: tmp_path / f"{name}.json")
    monkeypatch.setattr(enforcement, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(enforcement, "_get_active_profile", lambda: None)
    root = _home(tmp_path / "home", ["bash.kubectl+bash.helm", "edit"])
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    return root


def _call(tool: str = "Bash", command: str = "kubectl get pods", session: str = "s1", agent: str = "") -> str:
    """What one tool call puts in the context, claimed as the hook claims it."""
    payload: dict[str, Any] = {"tool_input": {"command": command}, "agent_id": agent, "cwd": ""}
    blocks = enforcement.pretool_blocks(payload, session, tool)
    context = "\n\n".join(text for _, text in blocks)
    enforcement.claim_told(payload, session, tool, context)
    return context


@pytest.mark.feature("doctrine-trigger-digest")
def test_the_first_matching_call_gets_the_digest_and_its_read_command_once(home: Path) -> None:
    assert _call(command="ls") == ""
    told = _call()
    assert f"{SECTION}: Fix in a worktree." in told
    assert f"agentihooks doctrine read '{SECTION}' --home {home}" in told
    assert "Never told." not in told
    assert _call() == "" and _call(tool="Edit") == ""


@pytest.mark.parametrize(("tool", "command"), [("Edit", ""), ("Bash", "helm list"), ("Bash", "cd x && kubectl get po")])
@pytest.mark.feature("doctrine-trigger-digest")
def test_every_trigger_of_the_section_matches(tool: str, command: str) -> None:
    assert SECTION in _call(tool, command)


@pytest.mark.feature("brain-proxy-session-parity")
def test_the_trigger_of_the_direct_brain_is_told_on_a_brain_tool_of_the_shared_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(_home(tmp_path / "brain", ["mcp__agentibrain"])))
    for other in ("brain_status", "brain_refresh", "recall_search"):
        assert _call(f"mcp__agentihooks__{other}") == ""
    assert SECTION in _call("mcp__agentihooks__brain_kb_search")
    assert SECTION in _call("mcp__agentihooks__brain_brain_feed", session="s2")
    assert SECTION in _call("mcp__agentibrain__kb_search", session="s3")


@pytest.mark.feature("doctrine-trigger-digest")
def test_a_compaction_tells_the_digest_once_more() -> None:
    from hooks import hook_manager

    assert SECTION in _call()
    hook_manager.on_pre_compact({"session_id": "s1"})
    assert SECTION in _call()
    assert _call() == ""


@pytest.mark.feature("doctrine-trigger-digest")
def test_each_session_and_sub_agent_is_told_on_its_own() -> None:
    assert SECTION in _call()
    assert SECTION in _call(session="s2")
    assert SECTION in _call(agent="a1")
    assert _call(agent="a1") == ""


@pytest.mark.feature("doctrine-trigger-digest")
def test_a_digest_the_context_left_out_is_told_on_the_next_call() -> None:
    payload: dict[str, Any] = {"tool_input": {"command": "kubectl get pods"}}
    assert enforcement.pretool_blocks(payload, "s1", "Bash")
    enforcement.claim_told(payload, "s1", "Bash", "another block")
    assert SECTION in _call()


@pytest.mark.feature("doctrine-trigger-digest")
def test_codex_gets_the_digest_after_the_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _home(tmp_path / "codex", ["bash.kubectl"], "The Codex home says so.")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setenv("CODEX_HOME", str(root))
    call = {"tool_name": "Bash", "tool_input": {"command": "kubectl get pods"}}

    payload = {"tool_input": call["tool_input"]}
    enforcement.pretool_blocks(payload, "s1", "Bash")
    enforcement.claim_told(payload, "s1", "Bash", "")
    told = enforcement.get_posttool_enforcements("s1", "", **call)

    assert told is not None and "The Codex home says so." in told and str(root) in told
    assert enforcement.get_posttool_enforcements("s1", "", **call) is None


@pytest.mark.parametrize("target", sorted(HOMES))
@pytest.mark.feature("doctrine-trigger-digest")
def test_each_harness_reads_its_own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str) -> None:
    from hooks.context import doctrine_triggers

    root = _home(tmp_path / target, ["write"], f"From {target}.")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    monkeypatch.setenv(HOMES[target], str(root))
    assert [entry["id"] for entry in doctrine_triggers.entries()] == [f"doctrine:{SECTION}"]
    assert f"From {target}." in doctrine_triggers.entries()[0]["message"]


@pytest.mark.parametrize("content", [None, "{", "[]", '{"docs": []}', '{"sidecar": null}'])
@pytest.mark.feature("doctrine-trigger-digest")
def test_a_home_without_a_readable_sidecar_tells_nothing(home: Path, content: str | None) -> None:
    index = home / "doctrine" / "index.json"
    index.unlink() if content is None else index.write_text(content)
    assert _call() == ""


@pytest.mark.feature("doctrine-trigger-digest")
def test_the_digests_stay_out_of_the_enforcement_list() -> None:
    assert enforcement.list_enforcements() == []
    assert enforcement.get_session_start_enforcements("s1") is None


@pytest.mark.feature("doctrine-trigger-digest")
def test_the_first_matching_call_tells_the_section_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = "## 2.1 Fast lane\n\nFix in a worktree, commit, build locally, then push to dev.\n"
    root = _home(tmp_path / "whole", ["bash.kubectl"], body=body)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    told = _call()
    assert f"{SECTION}: Fix in a worktree." in told
    assert body.strip() in told


@pytest.mark.feature("doctrine-trigger-digest")
def test_a_section_past_the_limit_tells_only_its_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import doctrine_triggers

    body = "x" * (doctrine_triggers.WHOLE_LIMIT + 1)
    root = _home(tmp_path / "long", ["bash.kubectl"], body=body)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    told = _call()
    assert f"agentihooks doctrine read '{SECTION}' --home {root}" in told
    assert body not in told
