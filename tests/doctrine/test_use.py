"""agentihooks doctrine use: the reading calls of sessions started after a moment, by MCP component."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts.doctrine import cli, use

pytestmark = pytest.mark.unit

SINCE = datetime(2026, 12, 1, 21, 0, tzinfo=UTC)
BEFORE = "2026-12-01T20:59:00.000Z"
AFTER = "2026-12-01T21:05:00.000Z"


def _claude(stamp: str, *calls: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    blocks = [{"type": "tool_use", "name": name, "input": arguments} for name, arguments in calls]
    return [
        {"type": "user", "timestamp": stamp, "message": {"content": "go"}},
        {"type": "assistant", "timestamp": stamp, "message": {"content": blocks}},
    ]


def _codex(stamp: str, *calls: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    items = [
        {"type": "response_item", "payload": {"type": "function_call", "name": name, "arguments": json.dumps(given)}}
        for name, given in calls
    ]
    return [{"type": "session_meta", "timestamp": stamp, "payload": {"id": "thread"}}, *items]


def _write(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def _report(root: Path) -> dict[str, Any]:
    return use.count(use.transcripts([root], SINCE), SINCE)


@pytest.mark.feature("pdo-standard-calls-count")
def test_standard_reads_are_counted_by_component(tmp_path: Path) -> None:
    _write(
        tmp_path / "projects" / "repo" / "new.jsonl",
        _claude(
            AFTER,
            ("ReadMcpResourceTool", {"server": "agentihooks", "uri": "doctrine://ci/3.1"}),
            ("mcp__agentihooks__read_resource", {"uri": "doctrine://index?q=land"}),
            ("mcp__agentihooks__read_resource", {"uri": "doctrine://docs/rule/worktrees"}),
            ("mcp__agentihooks__read_resource", {"uri": "project://rules/worktrees.md"}),
            ("mcp__agentihooks__list_resources", {"prefix": "skill://"}),
            ("mcp__agentihooks__get_prompt", {"name": "handoff"}),
            ("mcp__agentihooks__list_prompts", {}),
            ("mcp__agentihooks__timer_add", {"minutes": 5}),
        ),
    )

    report = _report(tmp_path)

    assert report["sessions"] == 1
    assert report["totals"] == {"old": 0, "resources": 2, "templates": 3, "prompts": 2}
    assert report["calls"]["resources"] == {"ReadMcpResourceTool": 1, "list_resources": 1}
    assert report["percent"]["old"] == 0.0


@pytest.mark.parametrize(
    "name",
    [
        "doctrine_read",
        "doctrine_lookup",
        "doctrine_index",
        "doctrine_brief",
        "resource_list",
        "prompt_get",
        "project_rules_read",
    ],
)
@pytest.mark.feature("pdo-standard-calls-count")
def test_a_call_to_a_reading_tool_of_our_own_counts_as_old(tmp_path: Path, name: str) -> None:
    _write(tmp_path / "projects" / "repo" / "new.jsonl", _claude(AFTER, (f"mcp__agentihooks__{name}", {"id": "x"})))

    assert _report(tmp_path)["calls"]["old"] == {name: 1}


@pytest.mark.feature("pdo-standard-calls-count")
def test_the_reload_tool_is_no_reading_tool(tmp_path: Path) -> None:
    _write(tmp_path / "projects" / "repo" / "new.jsonl", _claude(AFTER, ("mcp__agentihooks__doctrine_reload", {})))

    assert _report(tmp_path)["totals"]["old"] == 0


@pytest.mark.feature("pdo-standard-calls-count")
def test_the_shell_command_that_stood_for_a_reading_tool_counts_as_old(tmp_path: Path) -> None:
    _write(
        tmp_path / "projects" / "repo" / "new.jsonl",
        _claude(
            AFTER,
            ("Bash", {"command": "agentihooks doctrine read rule/worktrees --home /x"}),
            ("Bash", {"command": "agentihooks doctrine check"}),
        ),
    )

    assert _report(tmp_path)["calls"]["old"] == {"command doctrine read": 1}


@pytest.mark.feature("pdo-standard-calls-count")
def test_a_session_started_before_the_moment_is_left_out(tmp_path: Path) -> None:
    _write(tmp_path / "projects" / "repo" / "old.jsonl", _claude(BEFORE, ("mcp__agentihooks__doctrine_read", {})))

    report = _report(tmp_path)

    assert (report["sessions"], report["totals"]["old"]) == (0, 0)


@pytest.mark.feature("pdo-standard-calls-count")
def test_a_sub_agent_takes_the_start_of_the_session_that_ran_it(tmp_path: Path) -> None:
    project = tmp_path / "projects" / "repo"
    _write(project / "old.jsonl", _claude(BEFORE))
    _write(project / "old" / "subagents" / "agent-1.jsonl", _claude(AFTER, ("mcp__agentihooks__doctrine_read", {})))
    _write(project / "new.jsonl", _claude(AFTER))
    _write(project / "new" / "subagents" / "agent-2.jsonl", _claude(AFTER, ("mcp__agentihooks__resource_read", {})))

    report = _report(tmp_path)

    assert report["sessions"] == 1
    assert report["calls"]["old"] == {"resource_read": 1}


@pytest.mark.feature("pdo-standard-calls-count")
def test_codex_rollouts_are_read_and_another_server_is_not_ours(tmp_path: Path) -> None:
    _write(
        tmp_path / "sessions" / "2026" / "12" / "01" / "rollout-2026-12-01T21-05-00-thread.jsonl",
        _codex(
            AFTER,
            ("read_mcp_resource", {"server": "agentihooks", "uri": "skill://handoff/SKILL.md"}),
            ("read_mcp_resource", {"server": "agentibrain", "uri": "vault://note"}),
            ("list_mcp_resource_templates", {"server": "agentihooks"}),
            ("mcp__agentihooks__doctrine_lookup", {"query": "land"}),
            ("shell", {"command": ["bash", "-lc", "agentihooks doctrine index"]}),
        ),
    )

    report = _report(tmp_path)

    assert report["totals"] == {"old": 2, "resources": 1, "templates": 1, "prompts": 0}
    assert report["calls"]["old"] == {"command doctrine index": 1, "doctrine_lookup": 1}


@pytest.mark.feature("pdo-standard-calls-count")
def test_the_command_exits_1_on_an_old_call_and_0_without(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    clean = tmp_path / "clean"
    _write(clean / "projects" / "repo" / "new.jsonl", _claude(AFTER, ("mcp__agentihooks__read_resource", {"uri": "a"})))
    dirty = tmp_path / "dirty"
    _write(dirty / "projects" / "repo" / "new.jsonl", _claude(AFTER, ("mcp__agentihooks__doctrine_index", {})))
    since = SINCE.isoformat()

    assert cli.main(["use", "--since", since, "--root", str(clean)]) == 0
    assert json.loads(capsys.readouterr().out)["totals"]["resources"] == 1
    assert cli.main(["use", "--since", since, "--root", str(dirty)]) == 1
    assert json.loads(capsys.readouterr().out)["totals"]["old"] == 1


@pytest.mark.parametrize(
    "kind,name,field",
    [
        ("custom_tool_call", "exec", "input"),
        ("function_call", "functions.exec", "arguments"),
    ],
)
@pytest.mark.feature("pdo-standard-calls-count")
def test_real_codex_exec_rows_count_nested_calls(kind: str, name: str, field: str, tmp_path: Path) -> None:
    program = """const ignored = "tools.mcp__agentihooks__doctrine_read({})";
    // tools.mcp__agentihooks__doctrine_index({})
    text(await tools.read_mcp_resource({"server": "agentihooks", "uri": "doctrine://ci/3.1"}));
    text(await tools.mcp__agentihooks__doctrine_lookup({"query": "land"}));
    text(await tools.exec_command({"cmd": "agentihooks doctrine index"}));
    text(await tools.read_mcp_resource({"server": "agentibrain", "uri": "vault://note"}));"""
    rows = [
        {"type": "session_meta", "timestamp": AFTER, "payload": {"id": "thread"}},
        {"type": "response_item", "payload": {"type": kind, "name": name, field: program}},
    ]
    _write(tmp_path / "sessions" / "2027" / "01" / "02" / "rollout-real-shape.jsonl", rows)

    report = _report(tmp_path)

    assert report["totals"] == {"old": 2, "resources": 1, "templates": 0, "prompts": 0}
    assert report["unread"] == 0
    assert report["calls"]["old"] == {"command doctrine index": 1, "doctrine_lookup": 1}


@pytest.mark.feature("pdo-standard-calls-count")
def test_unread_rows_are_reported_and_make_the_command_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.doctrine import cli

    path = tmp_path / "projects" / "repo" / "new.jsonl"
    _write(path, _claude(AFTER))
    with path.open("a") as stream:
        stream.write("invalid-secret-transcript-body\n")
        stream.write(
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "name": "read_mcp_resource",
                        "arguments": "secret-invalid-json",
                    },
                }
            )
            + "\n"
        )

    assert cli.main(["use", "--since", SINCE.isoformat(), "--root", str(tmp_path)]) == 1
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert report["unread"] == 2
    assert report["totals"]["old"] == 0
    assert "secret" not in output.out + output.err


@pytest.mark.feature("pdo-standard-calls-count")
def test_dynamic_exec_arguments_are_unread_instead_of_clean(tmp_path: Path) -> None:
    _write(
        tmp_path / "sessions" / "2027" / "01" / "02" / "rollout-dynamic.jsonl",
        [
            {"type": "session_meta", "timestamp": AFTER, "payload": {"id": "thread"}},
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "input": "text(await tools.read_mcp_resource(args));",
                },
            },
        ],
    )

    report = _report(tmp_path)

    assert report["unread"] == 1


@pytest.mark.feature("pdo-standard-calls-count")
def test_missing_root_is_reported_instead_of_clean(tmp_path: Path) -> None:
    report = _report(tmp_path / "missing")

    assert report["unread"] == 1


@pytest.mark.feature("pdo-standard-calls-count")
def test_unknown_start_is_unread_and_three_roots_are_aggregated(tmp_path: Path) -> None:
    roots = [tmp_path / place for place in ("workstation", "hive-a", "hive-b")]
    for root in roots:
        _write(
            root / "projects" / "repo" / "new.jsonl",
            _claude(AFTER, ("read_mcp_resource", {"server": "agentihooks", "uri": "doctrine://ci/3.1"})),
        )
    _write(
        roots[0] / "projects" / "repo" / "unknown.jsonl",
        [
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "mcp__agentihooks__read_resource",
                            "input": {"uri": "doctrine://ci/3.1"},
                        }
                    ]
                },
            }
        ],
    )

    report = use.count(use.transcripts(roots, SINCE), SINCE)

    assert report["sessions"] == 3
    assert report["totals"]["resources"] == 3
    assert report["unread"] == 1


@pytest.mark.feature("pdo-standard-calls-count")
def test_native_reader_without_server_is_unread(tmp_path: Path) -> None:
    _write(
        tmp_path / "projects" / "repo" / "new.jsonl",
        _claude(AFTER, ("read_mcp_resource", {"uri": "doctrine://ci/3.1"})),
    )

    report = _report(tmp_path)

    assert report["totals"]["resources"] == 0
    assert report["unread"] == 1


@pytest.mark.feature("pdo-standard-calls-count")
def test_live_check_runs_the_saved_command_and_detects_a_broken_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import doctrine_use

    assert doctrine_use.check(tmp_path / "working")
    monkeypatch.setattr(cli, "main", lambda args: 0)
    assert not doctrine_use.check(tmp_path / "broken")


@pytest.mark.parametrize(
    "program",
    [
        "const alias = tools; await alias.mcp__agentihooks__doctrine_read({id: 'x'});",
        "const {mcp__agentihooks__doctrine_read: read} = tools; await read({id: 'x'});",
    ],
)
@pytest.mark.feature("pdo-standard-calls-count")
def test_unsupported_tool_aliases_are_unread(program: str, tmp_path: Path) -> None:
    rows = _codex(AFTER)
    rows.append({"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "input": program}})
    _write(tmp_path / "sessions" / "2027" / "01" / "02" / "rollout-alias.jsonl", rows)

    report = _report(tmp_path)

    assert report["unread"] == 1
    assert report["unread_rows"][0]["row"] == 2


@pytest.mark.feature("pdo-standard-calls-count")
def test_every_legacy_shell_command_counts(tmp_path: Path) -> None:
    _write(
        tmp_path / "projects" / "repo" / "new.jsonl",
        _claude(AFTER, ("Bash", {"command": "agentihooks doctrine read x; agentihooks doctrine index"})),
    )

    report = _report(tmp_path)

    assert report["totals"]["old"] == 2
    assert report["calls"]["old"] == {"command doctrine read": 1, "command doctrine index": 1}


@pytest.mark.parametrize(
    "command",
    [
        "grep -cE 'doctrine_read|agentihooks doctrine read' CLAUDE.md",
        'git commit -m "the start names no agentihooks doctrine index any more"',
        "cat >> notes.md <<'EOF'\n- agentihooks doctrine lookup is gone\nEOF",
        "echo agentihooks doctrine read rule/worktrees",
        "printf '%s ' agentihooks doctrine index",
    ],
)
@pytest.mark.feature("pdo-standard-calls-count")
def test_a_shell_command_that_only_names_the_old_command_in_a_text_is_no_call(tmp_path: Path, command: str) -> None:
    _write(tmp_path / "projects" / "repo" / "new.jsonl", _claude(AFTER, ("Bash", {"command": command})))

    report = _report(tmp_path)

    assert report["calls"]["old"] == {}
    assert report["unread"] == 0


@pytest.mark.parametrize(
    "command",
    [
        "cd /repo && timeout 30 /opt/venv/bin/agentihooks doctrine read rule/worktrees | head -5",
        'bash -lc "agentihooks doctrine read rule/worktrees"',
        'echo "$(agentihooks doctrine read rule/worktrees)"',
        "agentihooks doctrine read 'unclosed",
    ],
)
@pytest.mark.feature("pdo-standard-calls-count")
def test_the_old_command_run_behind_another_program_or_in_a_broken_line_still_counts(
    tmp_path: Path, command: str
) -> None:
    _write(tmp_path / "projects" / "repo" / "new.jsonl", _claude(AFTER, ("Bash", {"command": command})))

    assert _report(tmp_path)["calls"]["old"] == {"command doctrine read": 1}


@pytest.mark.parametrize(
    "command",
    [
        "FOO=1 agentihooks doctrine read rule/worktrees",
        "uv run agentihooks doctrine read rule/worktrees",
        "echo rule/worktrees | xargs agentihooks doctrine read",
        'for rule in a b; do agentihooks doctrine read "$rule"; done',
        "show() { agentihooks doctrine read rule/worktrees; }; show",
        "bash <<'EOF'\nagentihooks doctrine read rule/worktrees\nEOF",
        "( cd /repo && agentihooks doctrine read rule/worktrees ) 2>&1 | tail -3",
        "echo agentihooks doctrine read rule/worktrees | bash",
        ["bash", "-lc", "agentihooks doctrine read rule/worktrees"],
    ],
)
@pytest.mark.feature("pdo-standard-calls-count")
def test_no_form_a_shell_runs_the_old_command_in_is_missed(tmp_path: Path, command: str | list[str]) -> None:
    _write(tmp_path / "projects" / "repo" / "new.jsonl", _claude(AFTER, ("Bash", {"command": command})))

    assert "command doctrine read" in _report(tmp_path)["calls"]["old"]


@pytest.mark.feature("pdo-standard-calls-count")
def test_unrelated_tools_do_not_require_decodable_arguments(tmp_path: Path) -> None:
    rows = _codex(AFTER)
    rows.extend(
        [
            {
                "type": "response_item",
                "payload": {"type": "custom_tool_call", "name": "apply_patch", "input": "raw patch"},
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "input": "await tools.mcp__agentibrain__search(args); await tools.view_image(image);",
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "input": "await tools.mcp__agentihooks__doctrine_lookup(args);",
                },
            },
        ]
    )
    _write(tmp_path / "sessions" / "2027" / "01" / "02" / "rollout-unrelated.jsonl", rows)

    report = _report(tmp_path)

    assert report["unread"] == 0
    assert report["calls"]["old"] == {"doctrine_lookup": 1}


@pytest.mark.feature("pdo-standard-calls-count")
def test_undated_claude_metadata_is_not_a_session_or_unread_tool_row(tmp_path: Path) -> None:
    rows = [
        {"type": "custom-title", "customTitle": "private text"},
        *_claude(AFTER, ("mcp__agentihooks__read_resource", {"uri": "doctrine://ci/3.1"})),
    ]
    _write(tmp_path / "projects" / "repo" / "new.jsonl", rows)
    _write(tmp_path / "projects" / "repo" / "metadata.jsonl", [{"type": "tools-used", "tools": []}])

    report = _report(tmp_path)

    assert report["sessions"] == 1
    assert report["totals"]["resources"] == 1
    assert report["unread"] == 0


@pytest.mark.feature("pdo-standard-calls-count")
def test_linked_profile_homes_do_not_duplicate_calls(tmp_path: Path) -> None:
    root = tmp_path / "real"
    _write(
        root / "projects" / "repo" / "new.jsonl",
        _claude(AFTER, ("mcp__agentihooks__read_resource", {"uri": "doctrine://ci/3.1"})),
    )
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)

    report = use.count(use.transcripts([root, alias], SINCE), SINCE)

    assert report["sessions"] == 1
    assert report["totals"]["resources"] == 1


@pytest.mark.feature("pdo-standard-calls-count")
def test_dynamic_shell_without_reader_marker_passes(tmp_path: Path) -> None:
    rows = _codex(AFTER)
    rows.append(
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "name": "exec",
                "input": "const cmd = buildCommand(); await tools.exec_command({cmd});",
            },
        }
    )
    _write(tmp_path / "sessions" / "2027" / "01" / "02" / "rollout-dynamic-shell.jsonl", rows)

    report = _report(tmp_path)

    assert report["unread"] == 0
    assert report["totals"]["old"] == 0


@pytest.mark.parametrize("marker", ["doctrine", "resource_read", "resource_list", "prompt_get"])
@pytest.mark.feature("pdo-standard-calls-count")
def test_dynamic_shell_with_reader_marker_stays_unread(marker: str, tmp_path: Path) -> None:
    rows = _codex(AFTER)
    program = f"const cmd = buildCommand('{marker}'); await tools.exec_command({{cmd}});"
    rows.append({"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "input": program}})
    _write(tmp_path / "sessions" / "2027" / "01" / "02" / "rollout-dynamic-shell.jsonl", rows)

    report = _report(tmp_path)

    assert report["unread"] == 1
    assert report["unread_rows"][0]["row"] == 2


@pytest.mark.feature("pdo-standard-calls-count")
def test_copied_native_sessions_keep_each_call_once(tmp_path: Path) -> None:
    original = _codex(AFTER, ("read_mcp_resource", {"server": "agentihooks", "uri": "doctrine://ci/3.1"}))
    original[1]["payload"]["call_id"] = "first-read"
    extended = [
        *original,
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "read_mcp_resource",
                "call_id": "second-read",
                "arguments": json.dumps({"server": "agentihooks", "uri": "doctrine://ci/3.1"}),
            },
        },
    ]
    for folder, rows in (("home", original), ("stable-rollouts", extended)):
        _write(tmp_path / folder / "sessions" / "2027" / "01" / "02" / "rollout-copy.jsonl", rows)

    report = _report(tmp_path)

    assert report["sessions"] == 1
    assert report["totals"]["resources"] == 2


@pytest.mark.feature("pdo-standard-calls-count")
def test_archived_rollouts_under_rendered_homes_are_included(tmp_path: Path) -> None:
    _write(
        tmp_path / "rendered" / "codex" / "archived_sessions" / "rollout-archived.jsonl",
        _codex(AFTER, ("read_mcp_resource", {"server": "agentihooks", "uri": "doctrine://ci/3.1"})),
    )

    report = _report(tmp_path)

    assert report["sessions"] == 1
    assert report["totals"]["resources"] == 1


@pytest.mark.feature("pdo-standard-calls-count")
def test_the_command_reads_the_seat_homes_of_the_machine_by_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seats = tmp_path / ".agentihooks"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(seats))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".codex").mkdir()
    _write(
        seats / "cx" / "login" / "codex" / "sessions" / "2026" / "12" / "01" / "rollout-2026-12-01T21-05-00-hive.jsonl",
        _codex(AFTER, ("read_mcp_resource", {"server": "agentihooks", "uri": "doctrine://ci/3.1"})),
    )
    _write(
        seats / "claude-ai" / "seat" / "claude" / "projects" / "repo" / "seat.jsonl",
        _claude(AFTER, ("mcp__agentihooks__read_resource", {"uri": "doctrine://ci/3.1"})),
    )
    _write(
        seats / "profiles" / ".homes" / "role" / "one" / "claude" / "projects" / "repo" / "role.jsonl",
        _claude(AFTER, ("mcp__agentihooks__doctrine_read", {"id": "ci.3.1"})),
    )

    report = use.count(use.transcripts(use.default_roots(), SINCE), SINCE)

    assert report["sessions"] == 3
    assert report["totals"] == {"old": 1, "resources": 2, "templates": 0, "prompts": 0}
    assert report["unread"] == 0
