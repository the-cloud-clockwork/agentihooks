"""A sidecar trigger tells a section's digest on the first matching tool call of a session, and again after compaction."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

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
    for name in ("store", "delivery"):
        monkeypatch.setattr(enforcement, f"_{name}_path", lambda name=name: tmp_path / f"{name}.json")
    monkeypatch.setattr(enforcement, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(enforcement, "_get_active_profile", lambda: None)
    root = _home(tmp_path / "home", ["bash.kubectl+bash.helm", "edit"])
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    return root


def _call(tool: str = "Bash", command: str = "kubectl get pods", session: str = "s1", agent: str = "") -> str:
    from hooks import hook_manager

    payload: dict[str, Any] = {
        "tool_input": {"command": command},
        "tool_name": tool,
        "session_id": session,
        "agent_id": agent,
        "cwd": "",
    }
    blocks = [block for block in hook_manager._session_blocks(payload, session) if block[0] == "doctrine"]
    context = hook_manager._fit_pretool(blocks)
    hook_manager._claim_pretool(payload, context, True, None)
    return context


@pytest.mark.feature("doctrine-trigger-digest")
def test_the_first_matching_call_gets_the_digest_and_its_read_command_once(home: Path) -> None:
    assert _call(command="ls") == ""
    told = _call()
    assert f"{SECTION}: Fix in a worktree." in told
    assert "read resource doctrine://ci/2.1" in told
    assert "agentihooks doctrine" not in told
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
    from hooks.context import doctrine_triggers

    assert doctrine_triggers.blocks(payload, "s1", "Bash")
    doctrine_triggers.claim_told(payload, "s1", "Bash", "another block")
    assert SECTION in _call()


@pytest.mark.feature("doctrine-trigger-digest")
def test_codex_gets_the_digest_after_the_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import hook_manager
    from hooks.context import doctrine_triggers

    root = _home(tmp_path / "codex", ["bash.kubectl"], "The Codex home says so.")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setenv("CODEX_HOME", str(root))
    payload = {"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": "kubectl get pods"}}
    recorded: list[str] = []
    monkeypatch.setattr("hooks.common.inject_context", lambda text, **_: recorded.append(text))
    doctrine_triggers.claim_told(payload, "s1", "Bash", "")
    hook_manager.on_post_tool_use(payload)
    told = [text for text in recorded if "=== DOCTRINE ===" in text]
    assert len(told) == 1 and "The Codex home says so." in told[0]
    assert "read resource doctrine://ci/2.1" in told[0] and "agentihooks doctrine" not in told[0]
    recorded.clear()
    hook_manager.on_post_tool_use(payload)
    assert not any("=== DOCTRINE ===" in text for text in recorded)


@pytest.mark.feature("doctrine-trigger-digest")
@pytest.mark.parametrize("limit", ["budget", "host"])
def test_codex_retries_a_notice_the_final_emitter_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], limit: str
) -> None:
    from hooks.context import doctrine_triggers, injection_budget, injection_trace
    from hooks.targets import emitter

    root = _home(tmp_path / "codex", ["bash.kubectl"], "The Codex home says so.")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setenv("CODEX_HOME", str(root))
    monkeypatch.setattr(emitter, "_told", [])
    if limit == "budget":
        monkeypatch.setattr(injection_budget, "budget_chars", lambda: 1)
    else:
        monkeypatch.setattr(emitter, "capability_cap", lambda _: 1)
    traces: list[tuple[Any, ...]] = []
    monkeypatch.setattr(injection_trace, "record", lambda *args: traces.append(args))
    payload = {"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": "kubectl get pods"}}
    doctrine_triggers.inject_after_tool(payload)
    emitter.flush("PostToolUse")
    assert "The Codex home says so." not in capsys.readouterr().out
    assert not traces
    assert doctrine_triggers.due("s1", "Bash", payload["tool_input"], claim=False)

    monkeypatch.setattr(injection_budget, "budget_chars", lambda: None)
    monkeypatch.setattr(emitter, "capability_cap", lambda _: None)
    doctrine_triggers.inject_after_tool(payload)
    emitter.flush("PostToolUse")
    assert "The Codex home says so." in capsys.readouterr().out
    assert len(traces) == 1 and traces[0][:3] == ("s1", "doctrine", SECTION)
    doctrine_triggers.inject_after_tool(payload)
    emitter.flush("PostToolUse")
    assert "The Codex home says so." not in capsys.readouterr().out
    assert len(traces) == 1


@pytest.mark.feature("doctrine-trigger-digest")
@pytest.mark.parametrize("compiled", [False, True], ids=["legacy", "compiled"])
def test_codex_private_home_delivers_profile_doctrine_after_the_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], compiled: bool
) -> None:
    from hooks import hook_manager
    from hooks.context import injection_trace
    from hooks.targets import emitter
    from scripts.codex_session import supervisor
    from scripts.swarm.store import AgentRecord

    profile = _home(tmp_path / "profile", ["mcp__agentibrain"], body="Brain tool rules.")
    if compiled:
        _compiled(profile, tools=["mcp__agentibrain"])
    directory = tmp_path / "execution"
    directory.mkdir()
    spec = supervisor.Launch("fixture", AgentRecord("fixture", "eng", "task"), str(tmp_path), str(profile), {})
    private = supervisor.execution_home(spec, directory)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setenv("CODEX_HOME", private.environ["CODEX_HOME"])
    monkeypatch.setattr(emitter, "_told", [])
    traces: list[tuple[Any, ...]] = []
    monkeypatch.setattr(injection_trace, "record", lambda *args: traces.append(args))
    payload = {
        "session_id": "private-home",
        "tool_name": "mcp__agentibrain__vault_list",
        "tool_input": {"prefix": "", "limit": 1},
        "cwd": str(tmp_path),
    }
    hook_manager.on_post_tool_use(payload)
    emitter.flush("PostToolUse")
    output = capsys.readouterr().out
    assert "=== DOCTRINE ===" in output and SECTION in output
    assert "Brain tool rules." in output and "read resource doctrine://ci/2.1" in output
    assert "agentihooks doctrine" not in output
    assert len(traces) == 1 and traces[0][:3] == ("private-home", "doctrine", SECTION)
    hook_manager.on_post_tool_use(payload)
    emitter.flush("PostToolUse")
    assert "=== DOCTRINE ===" not in capsys.readouterr().out
    assert len(traces) == 1


@pytest.mark.parametrize("target", sorted(HOMES))
@pytest.mark.feature("doctrine-trigger-digest")
def test_each_harness_reads_its_own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str) -> None:
    from hooks.context import doctrine_triggers

    root = _home(tmp_path / target, ["write"], f"From {target}.")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    monkeypatch.setenv(HOMES[target], str(root))
    assert [entry["id"] for entry in doctrine_triggers.entries()] == [SECTION]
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
    assert "read resource doctrine://ci/2.1" in told
    assert "agentihooks doctrine" not in told
    assert body not in told


def _compiled(home: Path, identifier: str = SECTION, **triggers: list[str]) -> None:
    row = {"id": identifier, "digest": "Fix in a worktree.", "tools": [], "paths": [], "content": [], **triggers}
    (home / ".agentihooks-triggers.json").write_text(json.dumps({identifier: row}))


@pytest.mark.feature("doctrine-trigger-digest")
def test_first_git_push_is_one_bounded_doctrine_notice(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import doctrine_triggers

    _compiled(home, tools=["bash.git"])
    monkeypatch.setattr(doctrine_triggers, "_whole", lambda *_: "x" * 1900)
    rows = doctrine_triggers.due("push", "Bash", {"command": "git push"})
    assert len(rows) == 1
    assert len(rows[0]["message"]) <= 2000
    assert rows[0]["uri"] in rows[0]["message"]
    assert rows[0]["etag"] in rows[0]["message"]
    assert "\n→ " + rows[0]["uri"] in rows[0]["message"]


@pytest.mark.feature("doctrine-trigger-digest")
def test_second_git_push_is_silent_and_reset_repeats(home: Path) -> None:
    from hooks.context import doctrine_triggers

    _compiled(home, tools=["bash.git"])
    assert doctrine_triggers.due("push", "Bash", {"command": "git push"})
    assert doctrine_triggers.due("push", "Bash", {"command": "git push"}) == []
    doctrine_triggers.reset("push")
    assert doctrine_triggers.due("push", "Bash", {"command": "git push"})
    assert doctrine_triggers.due("push", "Bash", {"command": "git push"}) == []


@pytest.mark.parametrize("field", ["file_path", "notebook_path"])
@pytest.mark.feature("doctrine-trigger-digest")
def test_paths_match_the_compiled_table(home: Path, field: str) -> None:
    from hooks.context import doctrine_triggers

    _compiled(home, paths=["**/*.py"])
    assert doctrine_triggers.table(home)[0]["id"] == SECTION
    assert doctrine_triggers.due("path", "Write", {field: "/workspace/docs/readme.md"}) == []
    assert [row["id"] for row in doctrine_triggers.due("path", "Write", {field: "/workspace/app/main.py"})] == [SECTION]


@pytest.mark.parametrize("field", ["content", "new_string"])
@pytest.mark.feature("doctrine-trigger-digest")
def test_fastmcp_written_text_loads_fastmcp_zero(home: Path, field: str) -> None:
    from hooks.context import doctrine_triggers

    _compiled(home, "fastmcp.0", content=[r"from\s+fastmcp\s+import\s+FastMCP"])
    assert doctrine_triggers.due("text", "Write", {field: "from pathlib import Path"}) == []
    rows = doctrine_triggers.due("text", "Write", {field: "from fastmcp import FastMCP"})
    assert [row["id"] for row in rows] == ["fastmcp.0"]


@pytest.mark.feature("doctrine-trigger-digest")
def test_doctrine_trace_carries_address_and_content_etag(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hashlib import sha256

    from hooks.context import doctrine_triggers, injection_trace

    text = "The complete doctrine text.\n"
    _compiled(home, tools=["bash.git"])
    from scripts.profiles import doctrine

    monkeypatch.setattr(doctrine, "read", lambda *_: text)
    recorded: list[tuple[Any, ...]] = []
    monkeypatch.setattr(injection_trace, "record", lambda *args: recorded.append(args))
    rows = doctrine_triggers.due("trace", "Bash", {"command": "git push"})
    assert recorded == [
        (
            "trace",
            "doctrine",
            SECTION,
            "Fix in a worktree.",
            {"uri": rows[0]["uri"], "etag": sha256(text.encode()).hexdigest()},
        )
    ]


@pytest.mark.feature("doctrine-trigger-digest")
def test_doctrine_has_its_own_priority_and_atomic_budget() -> None:
    from hooks.context.injection_budget import KINDS, fit

    assert KINDS[KINDS.index("condition") + 1] == "doctrine"
    text = "doctrine " * 100
    context = fit([("doctrine", text)], 700)
    assert text not in context and "left out doctrine" in context


@pytest.mark.feature("doctrine-trigger-digest")
def test_compact_session_start_resets_doctrine(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import hook_manager
    from hooks.context import doctrine_triggers

    _compiled(home, tools=["bash.git"])
    assert doctrine_triggers.due("compact-start", "Bash", {"command": "git push"})
    monkeypatch.setattr(hook_manager, "_inject_refocus", lambda *_: None)
    monkeypatch.setattr(
        hook_manager, "_close_master_coding", lambda *_: (_ for _ in ()).throw(RuntimeError("stop after reset"))
    )
    with pytest.raises(RuntimeError, match="stop after reset"):
        hook_manager.on_session_start({"session_id": "compact-start", "source": "compact"})
    assert doctrine_triggers.due("compact-start", "Bash", {"command": "git push"})


def _doctrine_lint_rule_ids() -> tuple[set[str], str]:
    root = Path(__file__).resolve().parents[1]
    rule = yaml.safe_load((root / ".semgrep/features/doctrine-reading-names-no-tool.yml").read_text())
    fixture = (root / ".semgrep/features/doctrine-reading-names-no-tool.test.py").read_text()
    return {entry["id"] for entry in rule["rules"]}, fixture


@pytest.mark.feature("doctrine-reading-names-no-tool")
def test_the_tool_names_rule_is_registered_and_its_fixture_proves_it() -> None:
    ids, fixture = _doctrine_lint_rule_ids()
    assert "feature-doctrine-tool-names-retired" in ids
    assert "# ruleid: feature-doctrine-tool-names-retired" in fixture
    assert "# ok: feature-doctrine-tool-names-retired" in fixture


@pytest.mark.feature("doctrine-reading-names-no-command")
def test_the_command_spelling_rule_is_registered_and_its_fixture_proves_it() -> None:
    ids, fixture = _doctrine_lint_rule_ids()
    assert "feature-doctrine-command-spelling-limited" in ids
    assert "# ruleid: feature-doctrine-command-spelling-limited" in fixture
    assert "# ok: feature-doctrine-command-spelling-limited" in fixture
