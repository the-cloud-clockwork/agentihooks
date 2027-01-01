import json
import os
from pathlib import Path
from typing import Any

import pytest

from hooks.context import (
    compaction_gate,
    compaction_handoff,
    context_usage,
    doctrine_triggers,
    injection_trace,
    instructions_loaded,
    profile_chain,
    swarm_gates,
)
from scripts import cli_delegates, compaction_cli
from scripts.codex_context import CodexContext

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SESSION = "0a1b2c3d-0000-4000-8000-000000000001"
VARIABLE = "AGENTIHOOKS_COMPACTION_GATE"
BRIEF = {"command": "agentihooks compaction brief"}
PUSH = {"command": "git push origin HEAD"}


@pytest.fixture(autouse=True)
def _homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "state")
    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path / "state")
    monkeypatch.setattr("hooks.config.COMPACTION_HANDOFF", True)
    monkeypatch.setattr("hooks.config.COMPACTION_GATE", True)
    monkeypatch.setattr(compaction_handoff, "scratch_root", lambda: tmp_path / "scratchpad")
    home = tmp_path / "home"
    home.mkdir()
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"render": {"chain": ["anton"], "overlays": []}}))
    monkeypatch.setattr(doctrine_triggers, "session_home", lambda: home)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    names = ("AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK", "AGENTIHOOKS_QUICK_SEAT")
    for name in (*names, "CODEX_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)


def event(tmp_path: Path, folder: str = "repo", **more: Any) -> dict[str, Any]:
    repo = tmp_path / folder
    repo.mkdir(exist_ok=True)
    return {"session_id": SESSION, "cwd": str(repo), **more}


def compacted(tmp_path: Path) -> tuple[Path, Path]:
    compaction_handoff.start(event(tmp_path, source="startup"))
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    compaction_handoff.start(event(tmp_path, source="compact"))
    found = compaction_handoff.pair(SESSION, str(tmp_path / "repo"), {})
    assert found is not None
    return found


def clock(monkeypatch: pytest.MonkeyPatch, time: str) -> None:
    monkeypatch.setattr(compaction_handoff, "_now", lambda: f"{time}+00:00")
    monkeypatch.setattr(injection_trace, "_now", lambda: f"{time}Z")


def loaded(path: Path, reason: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"words of {path.parent.name}/{path.name}\n")
    instructions_loaded.record(
        {"session_id": SESSION, "file_path": str(path), "memory_type": "Project", "load_reason": reason}
    )


@pytest.mark.feature("compaction-handoff")
def test_a_compaction_closes_every_tool_call_and_a_plain_start_closes_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(swarm_gates, "GATES", ())
    compaction_handoff.start(event(tmp_path, source="startup"))
    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    compaction_handoff.start(event(tmp_path, source="compact"))
    for tool, asked in (("Bash", PUSH), ("Edit", {"file_path": "/x.py"}), ("Agent", {"prompt": "go on"})):
        refusal = compaction_gate.check(tool, asked, SESSION)
        assert refusal and refusal.startswith("BLOCKED") and "agentihooks compaction brief" in refusal
    assert swarm_gates.pretool("Bash", PUSH, SESSION) == compaction_gate.check("Bash", PUSH, SESSION)


@pytest.mark.feature("compaction-handoff")
def test_reading_the_inbox_a_handoff_and_the_seat_brief_pass_the_closed_gate(tmp_path: Path) -> None:
    compacted(tmp_path)
    for tool in ("Read", "Grep", "Glob", "ToolSearch", "mcp__inbox__reply"):
        assert compaction_gate.check(tool, {}, SESSION) is None
    for command in (
        "agentihooks seat brief",
        "agentihooks msg reply dec749c55bfa 'both pieces are on dev'",
        "agentihooks swarm rig-grade-swarm handoff /home/me/scratchpad/handoff.md",
        "cat /home/me/scratchpad/notes.md",
        'agentihooks msg reply dec749c55bfa "it costs $5"',
        'await tools.exec_command({cmd: "agentihooks seat brief"})',
    ):
        assert compaction_gate.check("Bash", {"command": command}, SESSION) is None
    for command in (
        "agentihooks compaction brief | head -3",
        "agentihooks compaction brief > /dev/null",
        "agentihooks msg reply x done && git push origin HEAD",
        "agentihooks seat brief; git push origin HEAD",
        "agentihooks msg reply x $(git push origin HEAD)",
        "agentihooks msg reply x ${HOME}",
        "agentihooks msg reply x hi#;git push origin HEAD",
        "agentihooks compaction brief#;git push origin HEAD",
        'git push origin HEAD # tools.exec_command({cmd: "agentihooks compaction brief"})',
        "rg --pre sh x /home/me/scratchpad/notes.md",
        "agentihooks seat brief\ngit push origin HEAD",
    ):
        assert compaction_gate.check("Bash", {"command": command}, SESSION)
    assert compaction_gate.check("Bash", PUSH, SESSION)


@pytest.mark.feature("compaction-handoff")
def test_the_brief_command_opens_the_gate_and_the_json_records_the_compaction(tmp_path: Path) -> None:
    data, _ = compacted(tmp_path)
    context_usage.record_context_usage(SESSION, {"context_window_size": 1_000_000, "used_percentage": 10.0})
    for _ in range(2):
        assert compaction_gate.check("Bash", PUSH, SESSION)
    assert compaction_gate.check("Bash", BRIEF, SESSION) is None
    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    row = json.loads(data.read_text())["compactions"][-1]
    assert row["trigger"] == "auto" and row["refused"] == 2 and row["gate_lifted_at"]
    assert row["context_tokens_after"] == context_usage.used_tokens(SESSION)


@pytest.mark.feature("compaction-handoff")
def test_a_command_hidden_behind_the_brief_does_not_open_the_gate(tmp_path: Path) -> None:
    compacted(tmp_path)
    for command in (
        "agentihooks compaction brief#;git push origin HEAD",
        'git push origin HEAD # tools.exec_command({cmd: "agentihooks compaction brief"})',
    ):
        assert compaction_gate.check("Bash", {"command": command}, SESSION)
    assert compaction_gate.check("Bash", PUSH, SESSION)
    assert (
        compaction_gate.check(
            "Bash", {"command": 'await tools.exec_command({cmd: "agentihooks compaction brief"})'}, SESSION
        )
        is None
    )
    assert compaction_gate.check("Bash", PUSH, SESSION) is None


@pytest.mark.feature("compaction-handoff")
def test_the_brief_of_the_named_session_opens_its_gate_and_no_other_program_does(tmp_path: Path) -> None:
    compacted(tmp_path)
    for command in (
        "./agentihooks compaction brief",
        "agentihooks compaction brief --session 9f8e7d6c-0000-4000-8000-000000000002",
        f"agentihooks compaction brief --session {SESSION} --more",
    ):
        assert compaction_gate.check("Bash", {"command": command}, SESSION)
    assert compaction_gate.check("Bash", PUSH, SESSION)
    named = {"command": f"/home/me/.local/bin/agentihooks compaction brief --session {SESSION}"}
    assert compaction_gate.check("Bash", named, SESSION) is None
    assert compaction_gate.check("Bash", PUSH, SESSION) is None


@pytest.mark.feature("compaction-handoff")
def test_many_compactions_do_not_push_the_instruction_files_out_of_the_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, "2026-12-31T10:00:00")
    loaded(tmp_path / "sub" / "CLAUDE.md", "nested_traversal")
    clock(monkeypatch, "2026-12-31T11:00:00")
    compaction_handoff.start(event(tmp_path, source="startup"))
    for _ in range(300):
        compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
        compaction_handoff.start(event(tmp_path, source="compact"))
    told = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    assert told is not None and "words of sub/CLAUDE.md" in told
    assert told.count('"trigger": "auto"') == compaction_gate.SHOWN_COMPACTIONS
    assert '"compactions": 300' in told


@pytest.mark.feature("compaction-handoff")
def test_a_compaction_whose_snapshot_failed_is_still_recorded_and_its_files_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, "2026-12-31T10:00:00")
    loaded(tmp_path / "sub" / "CLAUDE.md", "nested_traversal")
    compaction_handoff.start(event(tmp_path, source="startup"))
    clock(monkeypatch, "2026-12-31T11:00:00")
    compaction_handoff.start(event(tmp_path, source="compact"))
    assert compaction_gate.check("Bash", PUSH, SESSION)
    assert compaction_gate.check("Bash", BRIEF, SESSION) is None
    found = compaction_handoff.pair(SESSION, str(tmp_path / "repo"), {})
    assert found is not None
    rows = json.loads(found[0].read_text())["compactions"]
    assert len(rows) == 1 and rows[0]["refused"] == 1 and rows[0]["gate_lifted_at"] and rows[0]["at"]
    told = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    assert told is not None and "words of sub/CLAUDE.md" in told


@pytest.mark.feature("compaction-handoff")
def test_a_named_agent_whose_first_event_is_a_tool_call_keeps_one_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-0002")
    (tmp_path / "repo").mkdir()
    monkeypatch.chdir(tmp_path / "repo")
    context_usage.record_context_usage(SESSION, {"context_window_size": 1_000_000, "used_percentage": 56.0})
    refusal = compaction_gate.check("Bash", PUSH, SESSION)
    compaction_handoff.start(event(tmp_path, source="startup"))
    found = compaction_handoff.own_pair(SESSION, str(tmp_path / "repo"), os.environ)
    assert found and refusal and str(found[1]) in refusal
    assert found[1].parent == tmp_path / "scratchpad" / "repo" / "engineer-a1b2c3-0002" / "session-0a1b2c3d"


@pytest.mark.feature("compaction-handoff")
def test_a_sub_agent_is_never_held_by_the_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(swarm_gates, "GATES", ())
    compacted(tmp_path)
    assert swarm_gates.pretool("Bash", PUSH, SESSION, "a1b2") is None
    assert swarm_gates.pretool("Bash", PUSH, SESSION)
    compaction_gate.check("Bash", BRIEF, SESSION)
    compaction_handoff.start(event(tmp_path, source="compact", agent_id="a1b2"))
    assert swarm_gates.pretool("Bash", PUSH, SESSION) is None


@pytest.mark.feature("compaction-handoff")
def test_the_switch_leaves_the_gate_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.config.COMPACTION_GATE", False)
    compacted(tmp_path)
    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    monkeypatch.setattr("hooks.config.COMPACTION_GATE", True)
    compaction_handoff.start(event(tmp_path, source="compact"))
    assert compaction_gate.check("Bash", PUSH, SESSION)
    monkeypatch.setattr("hooks.config.COMPACTION_GATE", False)
    assert compaction_gate.check("Bash", PUSH, SESSION) is None


@pytest.mark.feature("compaction-handoff")
def test_a_session_that_moves_to_another_repository_keeps_its_one_pair(tmp_path: Path) -> None:
    data, markdown = compacted(tmp_path)
    compaction_handoff.order(event(tmp_path, folder="other", prompt="an order typed in another repository"))
    compaction_handoff.snapshot(event(tmp_path, folder="other", trigger="manual"))
    doc = json.loads(data.read_text())
    assert [row["text"] for row in doc["orders"]] == ["an order typed in another repository"]
    assert [row["trigger"] for row in doc["compactions"]] == ["auto", "manual"]
    assert not (tmp_path / "scratchpad" / "other").exists()
    assert compaction_handoff.own_pair(SESSION, str(tmp_path / "other"), {}) == (data, markdown)


@pytest.mark.feature("compaction-handoff")
def test_the_brief_prints_the_markdown_the_orders_and_the_state_of_the_json(tmp_path: Path) -> None:
    compaction_handoff.order(event(tmp_path, prompt="no session above 600k"))
    data, markdown = compacted(tmp_path)
    markdown.write_text("# Compaction handoff\n\n## Intent\n\nkeep the rig alive\n")
    compaction_handoff.order(event(tmp_path, prompt="an order typed after the compaction"))
    told = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    assert told is not None
    assert "keep the rig alive" in told and str(markdown) in told and str(data) in told
    assert told.index("no session above 600k") < told.index("an order typed after the compaction")
    assert '"compact_at": 600000' in told and '"trigger": "auto"' in told
    assert [row["text"] for row in json.loads(data.read_text())["orders"]][-1] == "an order typed after the compaction"
    assert "empty template" not in told
    markdown.write_text(compaction_handoff.TEMPLATE)
    again = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    assert again and "empty template" in again


@pytest.mark.feature("compaction-handoff")
def test_the_brief_prints_only_the_instruction_files_the_harness_did_not_load_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, nested, rule = tmp_path / "CLAUDE.md", tmp_path / "sub" / "CLAUDE.md", tmp_path / "rules" / "python.md"
    stale = tmp_path / "old" / "CLAUDE.md"
    clock(monkeypatch, "2026-12-31T10:00:00")
    loaded(root, "session_start")
    loaded(nested, "nested_traversal")
    loaded(rule, "path_glob_match")
    loaded(stale, "compact")
    clock(monkeypatch, "2026-12-31T11:00:00")
    compacted(tmp_path)
    clock(monkeypatch, "2026-12-31T11:00:05")
    loaded(root, "compact")
    told = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    assert told is not None
    assert "words of sub/CLAUDE.md" in told and "words of old/CLAUDE.md" in told
    assert f"words of {tmp_path.name}/CLAUDE.md" not in told and str(root) in told
    assert str(rule) in told and "words of rules/python.md" not in told


@pytest.mark.feature("compaction-handoff")
def test_the_brief_stays_within_its_budget_and_names_what_it_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, "2026-12-31T10:00:00")
    large = tmp_path / "large" / "CLAUDE.md"
    loaded(large, "nested_traversal")
    large.write_text("x" * (compaction_gate.BUDGET + 1))
    for number in range(40):
        compaction_handoff.order(event(tmp_path, prompt=f"order {number:02d} " + "w" * 600))
    clock(monkeypatch, "2026-12-31T11:00:00")
    data, _ = compacted(tmp_path)
    told = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    assert told is not None and len(told) <= compaction_gate.BUDGET
    assert "order 39 " in told and "order 00 " not in told
    assert str(data.with_name(compaction_handoff.ORDERS_NAME)) in told
    assert str(large) in told and "x" * 100 not in told


@pytest.mark.feature("compaction-handoff")
def test_codex_puts_its_start_context_back_so_the_brief_prints_no_instruction_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    clock(monkeypatch, "2026-12-31T10:00:00")
    loaded(tmp_path / "sub" / "AGENTS.md", "nested_traversal")
    clock(monkeypatch, "2026-12-31T11:00:00")
    compacted(tmp_path)
    told = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    assert told is not None and "words of sub/AGENTS.md" not in told
    assert "Codex puts its start context back" in told


@pytest.mark.feature("compaction-handoff")
def test_the_command_prints_the_brief_of_the_session_that_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, markdown = compacted(tmp_path)
    markdown.write_text("## Intent\n\nkeep the rig alive\n")
    assert cli_delegates.delegated_cli(["compaction", "brief"]) is compaction_cli.main
    monkeypatch.chdir(tmp_path / "repo")
    for name in compaction_cli.SESSION_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    assert compaction_cli.main(["brief"]) == 1
    assert "no session" in capsys.readouterr().err
    monkeypatch.setenv("CODEX_THREAD_ID", SESSION)
    assert compaction_cli.main(["brief"]) == 0
    assert "keep the rig alive" in capsys.readouterr().out
    monkeypatch.delenv("CODEX_THREAD_ID")
    assert compaction_cli.main(["brief", "--session", SESSION]) == 0
    assert "keep the rig alive" in capsys.readouterr().out


@pytest.mark.feature("compaction-handoff")
def test_the_command_lists_each_open_session_with_the_window_it_really_runs_with(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    older, current, silent = SESSION, SESSION[:-1] + "2", "codex-13-77"
    for session, window in ((older, "933000"), (current, "633000")):
        monkeypatch.setenv(context_usage.WINDOW_VARIABLE, window)
        context_usage.record_context_usage(session, {"context_window_size": 1_000_000, "used_percentage": 44.0})
    live = {
        older: {"pid": 11, "name": "antoncore-servers", "cwd": "/w/antoncore"},
        current: {"pid": 12, "cwd": "/w"},
        silent: {"pid": 13, "harness": "codex"},
    }
    monkeypatch.setattr("hooks.context.broadcast.running_agents", lambda: live)
    assert cli_delegates.delegated_cli(["compaction", "sessions"]) is compaction_cli.main
    assert compaction_cli.main(["sessions", "--json"]) == 0
    rows = {row["session"]: row for row in json.loads(capsys.readouterr().out)}
    assert list(rows) == [older, current, silent]
    assert rows[older] == {
        "session": older,
        "name": "antoncore-servers",
        "pid": 11,
        "cwd": "/w/antoncore",
        "tokens": 440_000,
        "window": 933_000,
        "compacts_at": 900_000,
        "installed": 600_000,
        "state": compaction_cli.OLDER,
    }
    assert (rows[current]["compacts_at"], rows[current]["state"]) == (600_000, compaction_cli.AS_INSTALLED)
    assert (rows[silent]["tokens"], rows[silent]["window"], rows[silent]["compacts_at"]) == (None, None, None)
    assert rows[silent]["state"] == compaction_cli.UNKNOWN
    assert len({compaction_cli.OLDER, compaction_cli.AS_INSTALLED, compaction_cli.UNKNOWN}) == 3
    assert compaction_cli.main(["sessions"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3
    assert all(word in lines[0] for word in (older[:8], "antoncore-servers", "440", "900", "600", compaction_cli.OLDER))
    assert compaction_cli.AS_INSTALLED in lines[1] and compaction_cli.UNKNOWN in lines[2]


@pytest.mark.feature("compaction-handoff")
def test_the_feature_check_holds_the_window_a_session_runs_with(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import compaction_handoff as feature

    monkeypatch.setenv(context_usage.WINDOW_VARIABLE, "633000")
    assert feature.window_held() is True
    assert feature.window_held in feature.PARTS
    monkeypatch.setattr(context_usage, "window_in", lambda _environ: None)
    assert feature.window_held() is False


CAPPED = 'text(await tools.exec_command({cmd:"agentihooks compaction brief",max_output_tokens:100}))'


@pytest.mark.feature("compaction-handoff")
def test_a_codex_brief_that_caps_its_output_below_the_brief_does_not_open_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    data, markdown = compacted(tmp_path)
    markdown.write_text("## Intent\n\n" + "keep the rig alive " * 200)
    refusal = compaction_gate.check("Bash", {"command": CAPPED}, SESSION)
    assert refusal and refusal != compaction_gate.REFUSAL
    assert "100 tokens" in refusal and "whole output" in refusal
    assert compaction_gate.check("Bash", PUSH, SESSION) == compaction_gate.REFUSAL
    roomy = CAPPED.replace("max_output_tokens:100", "max_output_tokens:20000")
    assert compaction_gate.check("Bash", {"command": roomy}, SESSION) is None
    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    assert compaction_gate.check("Bash", {"command": CAPPED}, SESSION) is None
    assert json.loads(data.read_text())["compactions"][-1]["refused"] == 2


@pytest.mark.feature("compaction-handoff")
@pytest.mark.parametrize(
    "program",
    [
        'text(await tools.exec_command({cmd:"agentihooks compaction brief"}))',
        'text(await tools.exec_command({cmd:"agentihooks compaction brief",yield_time_ms:100}))',
        'text(await tools.exec_command({"cmd":"agentihooks compaction brief","max_output_tokens":9000}))',
    ],
)
def test_a_codex_brief_with_no_cap_or_room_for_the_whole_brief_opens_the_gate_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    compacted(tmp_path)
    assert compaction_gate.check("Bash", {"command": program}, SESSION) is None
    assert compaction_gate.check("Bash", PUSH, SESSION) is None


@pytest.mark.feature("compaction-handoff")
def test_the_refusal_after_a_compaction_says_to_read_the_whole_brief() -> None:
    assert "read its whole output" in compaction_gate.REFUSAL
    assert "output cap" in compaction_gate.REFUSAL


@pytest.mark.feature("compaction-handoff")
def test_the_gate_switch_is_shipped_and_the_docs_name_the_command() -> None:
    shipped = json.loads((ROOT / "profiles/_base/env.defaults.json").read_text())
    assert shipped[VARIABLE] == "true"
    words = " ".join((ROOT / "docs/reference/compaction-handoff.md").read_text().split())
    assert f"`{VARIABLE}`" in words and "`agentihooks compaction brief`" in words


@pytest.mark.feature("compaction-handoff")
def test_the_fresh_session_check_holds_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import compaction_handoff as feature

    assert feature.gate_held() is True
    monkeypatch.setattr(compaction_gate, "check", lambda *_asked: None)
    assert feature.gate_held() is False


def used(percent: float) -> None:
    context_usage.record_context_usage(SESSION, {"context_window_size": 1_000_000, "used_percentage": percent})


def started(tmp_path: Path) -> Path:
    compaction_handoff.start(event(tmp_path, source="startup"))
    found = compaction_handoff.pair(SESSION, str(tmp_path / "repo"), {})
    assert found is not None
    os.utime(found[1], (1, 1))
    return found[1]


@pytest.mark.feature("compaction-handoff")
def test_near_the_limit_tool_calls_wait_until_the_markdown_is_written(tmp_path: Path) -> None:
    markdown = started(tmp_path)
    used(54.9)
    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    used(55.0)
    refusal = compaction_gate.check("Bash", PUSH, SESSION)
    assert refusal and refusal.startswith("BLOCKED") and str(markdown) in refusal and "550" in refusal
    assert compaction_gate.check("Write", {"file_path": str(tmp_path / "other.md")}, SESSION)
    for tool, asked in (
        ("Read", {"file_path": str(markdown)}),
        ("Write", {"file_path": str(markdown)}),
        ("Edit", {"file_path": str(markdown)}),
        ("Edit", {"content": f"*** Update File: {markdown}\n+keep the rig alive"}),
        ("Bash", {"command": "agentihooks msg reply dec749c55bfa 'wait'"}),
    ):
        assert compaction_gate.check(tool, asked, SESSION) is None
    markdown.write_text("## Intent\n\nkeep the rig alive\n")
    assert compaction_gate.check("Bash", PUSH, SESSION) is None


@pytest.mark.feature("compaction-handoff")
def test_the_margin_moves_the_edge_and_the_switches_leave_it_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started(tmp_path)
    used(56.0)
    monkeypatch.setattr("hooks.config.COMPACTION_MARGIN", 30)
    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    used(57.0)
    assert compaction_gate.check("Bash", PUSH, SESSION)
    for switch in ("COMPACTION_GATE", "COMPACTION_HANDOFF"):
        monkeypatch.setattr(f"hooks.config.{switch}", False)
        assert compaction_gate.check("Bash", PUSH, SESSION) is None
        monkeypatch.setattr(f"hooks.config.{switch}", True)
    shipped = json.loads((ROOT / "profiles/_base/env.defaults.json").read_text())
    assert shipped["AGENTIHOOKS_COMPACTION_MARGIN"] == "50"
    words = " ".join((ROOT / "docs/reference/compaction-handoff.md").read_text().split())
    assert "`AGENTIHOOKS_COMPACTION_MARGIN`" in words


@pytest.mark.feature("compaction-handoff")
@pytest.mark.parametrize("name", ["AGENTIHOOKS_SWARM", "AGENTIHOOKS_QUICK_SEAT"])
def test_a_seat_that_hands_over_is_not_asked_to_prepare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    started(tmp_path)
    used(58.0)
    monkeypatch.setenv(name, "rig")
    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    monkeypatch.delenv(name)
    assert compaction_gate.check("Bash", PUSH, SESSION)


@pytest.mark.feature("compaction-handoff")
def test_the_preparation_is_asked_once_for_each_approach_to_the_limit(tmp_path: Path) -> None:
    markdown = started(tmp_path)
    used(56.0)
    assert compaction_gate.check("Bash", PUSH, SESSION)
    markdown.write_text("## Intent\n\nkeep the rig alive\n")
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    compaction_handoff.start(event(tmp_path, source="compact"))
    assert compaction_gate.check("Bash", BRIEF, SESSION) is None
    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    used(12.0)
    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    os.utime(markdown, (1, 1))
    used(56.0)
    assert compaction_gate.check("Bash", PUSH, SESSION)


def codex(monkeypatch: pytest.MonkeyPatch, found: CodexContext | None) -> list[str]:
    asked: list[str] = []

    def read(session: str) -> CodexContext | None:
        asked.append(session)
        return found

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setattr("scripts.codex_context.codex_context", read)
    return asked


@pytest.mark.parametrize(
    ("window", "below", "above", "limit"),
    [(828_400, 549_000, 551_000, 600), (400_000, 327_000, 330_000, 378)],
    ids=["a window above the limit", "a window below the limit"],
)
@pytest.mark.feature("compaction-handoff")
def test_a_codex_session_is_asked_to_prepare_before_the_limit_its_window_allows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, window: int, below: int, above: int, limit: int
) -> None:
    markdown = started(tmp_path)
    codex(monkeypatch, CodexContext(used=below, window=window))
    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    codex(monkeypatch, CodexContext(used=above, window=window))

    refusal = compaction_gate.check("Bash", PUSH, SESSION)

    assert refusal and str(markdown) in refusal and f"compacts at {limit} thousand" in refusal
    other = str(tmp_path / "other.py")
    assert compaction_gate.check("Edit", {"file_path": other, "file_paths": [other]}, SESSION)
    assert compaction_gate.check("Edit", {"file_path": other, "file_paths": [other, str(markdown)]}, SESSION) is None


@pytest.mark.feature("compaction-handoff")
def test_a_codex_session_whose_record_tells_no_size_is_not_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started(tmp_path)
    asked = codex(monkeypatch, None)

    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    assert asked == [SESSION]


@pytest.mark.feature("compaction-handoff")
def test_the_json_of_a_codex_session_holds_its_context_size_and_the_limit_of_its_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex(monkeypatch, CodexContext(used=445_000, window=500_000))
    compaction_handoff.start(event(tmp_path, source="startup"))
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    codex(monkeypatch, CodexContext(used=44_010, window=500_000))
    compaction_handoff.start(event(tmp_path, source="compact"))
    codex(monkeypatch, CodexContext(used=40_000, window=500_000))
    assert compaction_gate.check("Bash", PUSH, SESSION)
    assert compaction_gate.check("Bash", BRIEF, SESSION) is None

    found = compaction_handoff.pair(SESSION, str(tmp_path / "repo"), {})
    assert found is not None
    doc = json.loads(found[0].read_text())
    (row,) = doc["compactions"]
    assert (row["context_tokens"], row["context_tokens_at_cut"], row["context_tokens_after"]) == (
        445_000,
        445_000,
        40_000,
    )
    assert (doc["numbers"]["context_tokens"], doc["numbers"]["compact_at"]) == (44_010, 473_684)


@pytest.mark.feature("compaction-handoff")
def test_a_claude_session_never_reads_a_codex_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = codex(monkeypatch, CodexContext(used=700_000, window=828_400))
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    started(tmp_path)

    assert compaction_gate.check("Bash", PUSH, SESSION) is None
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    compaction_handoff.start(event(tmp_path, source="compact"))
    assert compaction_gate.check("Bash", BRIEF, SESSION) is None
    assert asked == []
