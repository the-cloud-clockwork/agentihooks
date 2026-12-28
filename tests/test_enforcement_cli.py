import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import enforcement_cli, install


def _git(*args: str, cwd) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    _git("init", "-q", cwd=root)
    return root


def _run(monkeypatch, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["agentihooks", *args])
    install.main()


def test_local_set_list_and_clear(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(repo)
    _run(monkeypatch, "enforcement", "set", "--local", "project reminder", "10")
    created = capsys.readouterr().out
    assert "local, told once at session start and once after each compaction" in created

    store = repo / ".agentihooks" / "enforcements.json"
    entry = json.loads(store.read_text())["enforcements"][0]
    assert entry["message"] == "project reminder"
    assert entry["cadence"] == 10

    _run(monkeypatch, "enforcement", "list", "--local")
    listed = capsys.readouterr().out
    assert "Active enforcements: 1" in listed
    assert "[1/1] LOCAL" in listed
    assert f"ID: {entry['id']}" in listed
    assert "Cadence: 10 (kept for compatibility, ignored)" in listed
    assert "project reminder" in listed

    _run(monkeypatch, "enforcement", "clear", "--local", "--id", entry["id"])
    assert "Cleared 1 enforcement" in capsys.readouterr().out
    assert json.loads(store.read_text()) == {"enforcements": []}


def test_local_command_outside_git_project_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["agentihooks", "enforcement", "list", "--local"])
    with pytest.raises(SystemExit) as exc:
        install.main()
    assert exc.value.code == 1
    assert "not inside a Git project" in capsys.readouterr().err
    assert not (tmp_path / ".agentihooks").exists()


def test_list_wraps_long_messages(monkeypatch, capsys):
    monkeypatch.setattr(
        enforcement_cli.shutil, "get_terminal_size", lambda fallback=(80, 24): os.terminal_size((60, 24))
    )
    enforcement_cli.print_enforcements(
        [
            {
                "source": "runtime",
                "id": "long-message",
                "cadence": 5,
                "tag": "doctrine",
                "message": "A long enforcement message that must wrap across terminal lines instead of overflowing.",
            }
        ]
    )
    output = capsys.readouterr().out
    assert "[1/1] RUNTIME" in output
    assert "    A long enforcement message that must wrap across" in output
    assert "    terminal lines instead of overflowing." in output


def test_set_with_matcher_between_positionals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "enforcements.json"
    monkeypatch.setattr("hooks.context.enforcement._store_path", lambda: store)
    _run(monkeypatch, "enforcement", "set", "reads only", "--matcher", "bash.kubectl", "4")
    assert "told once on the first bash.kubectl call" in capsys.readouterr().out
    entry = json.loads(store.read_text())["enforcements"][0]
    assert (entry["message"], entry["cadence"], entry["matcher"]) == ("reads only", 4, "bash.kubectl")

    _run(monkeypatch, "enforcement", "list")
    assert "Matcher: bash.kubectl" in capsys.readouterr().out


def test_set_rejects_invalid_matcher(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("hooks.context.enforcement._store_path", lambda: tmp_path / "enforcements.json")
    with pytest.raises(SystemExit):
        _run(monkeypatch, "enforcement", "set", "x", "--matcher", "a*b")
    assert "invalid characters" in capsys.readouterr().err


def test_set_rule_resolves_path_and_lists_metadata(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    rule = repo / "rules" / "deploy.md"
    rule.parent.mkdir()
    rule.write_text("# Deploy rule\n\nUse GitOps.\n")

    _run(monkeypatch, "enforcement", "set", "--local", "--type", "rule", "--path", "rules/deploy.md")
    created = capsys.readouterr().out
    assert f"rule={rule.resolve()}" in created

    entry = json.loads((repo / ".agentihooks" / "enforcements.json").read_text())["enforcements"][0]
    assert entry["type"] == "rule"
    assert entry["path"] == str(rule.resolve())
    assert "message" not in entry

    _run(monkeypatch, "enforcement", "list", "--local")
    listed = capsys.readouterr().out
    assert "Type: rule" in listed
    assert f"Path: {rule.resolve()}" in listed


def test_set_rule_requires_path(monkeypatch, capsys):
    with pytest.raises(SystemExit):
        _run(monkeypatch, "enforcement", "set", "--type", "rule")
    assert "--path is required" in capsys.readouterr().err


def test_conditions_list_shows_layers_and_matches(tmp_path, monkeypatch, capsys):
    bundle = tmp_path / "bundle"
    conditions_dir = bundle / ".claude" / "conditions"
    conditions_dir.mkdir(parents=True)
    (conditions_dir / "pre-bash.git-guard.sh").write_text("echo")
    (conditions_dir / "pre-bash.sh").write_text("echo")
    monkeypatch.setattr("hooks.context.profile_chain.read_state", lambda: {"bundle": {"path": str(bundle)}})
    _run(monkeypatch, "conditions", "list", "--tool", "Bash", "--command", "cd x && git push")
    out = capsys.readouterr().out
    assert "[1 condition(s)]" in out
    assert "Invalid files: 1" in out
    assert "pre Bash 'cd x && git push': pre-bash.git-guard.sh" in out


@pytest.fixture
def ambient_conditions(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conditions_dir = repo / ".agentihooks" / "conditions"
    conditions_dir.mkdir(parents=True)
    (conditions_dir / "pre-any-ambient.sh").write_text("echo")
    monkeypatch.chdir(repo)


@pytest.fixture
def one_condition_per_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ambient_conditions: None) -> None:
    project = tmp_path / "isolated"
    project.mkdir()
    _git("init", "-q", cwd=project)
    monkeypatch.chdir(project)
    conditions_dir = tmp_path / "bundle" / ".claude" / "conditions"
    conditions_dir.mkdir(parents=True)
    for name in ("pre-bash-guard.sh", "post-any-trim.sh", "stop-idle.sh", "start-greet.sh"):
        (conditions_dir / name).write_text("echo")
    monkeypatch.setattr(
        "hooks.context.profile_chain.read_state", lambda: {"bundle": {"path": str(tmp_path / "bundle")}}
    )


@pytest.mark.parametrize("step, name", [("pre", "guard"), ("post", "trim"), ("stop", "idle"), ("start", "greet")])
def test_conditions_list_filters_by_step(one_condition_per_step, monkeypatch, capsys, step, name):
    _run(monkeypatch, "conditions", "list", "--step", step)
    out = capsys.readouterr().out
    assert "Conditions: 1" in out
    assert f"  {step:<4}  " in out and name in out


def test_conditions_list_without_step_shows_every_step(one_condition_per_step, monkeypatch, capsys):
    _run(monkeypatch, "conditions", "list")
    assert "Conditions: 4" in capsys.readouterr().out


def test_conditions_list_tool_reports_only_the_tool_steps(one_condition_per_step, monkeypatch, capsys):
    _run(monkeypatch, "conditions", "list", "--tool", "Bash", "--command", "ls")
    reports = [line for line in capsys.readouterr().out.splitlines() if "Bash 'ls':" in line]
    assert reports == ["pre Bash 'ls': pre-bash-guard.sh", "post Bash 'ls': post-any-trim.sh"]


@pytest.mark.parametrize("step", ["stop", "start"])
def test_conditions_list_tool_reports_nothing_for_a_step_without_tools(
    one_condition_per_step, monkeypatch, capsys, step
):
    _run(monkeypatch, "conditions", "list", "--step", step, "--tool", "Bash", "--command", "ls")
    assert "Bash 'ls':" not in capsys.readouterr().out


def test_conditions_list_help_names_the_steps(monkeypatch, capsys):
    with pytest.raises(SystemExit):
        _run(monkeypatch, "conditions", "--help")
    out = " ".join(capsys.readouterr().out.split())
    assert "--step {pre,post,stop,start} Only this step" in out
