"""The example connector: the rules of a repository, only where the harness does not read them itself."""

import json
import subprocess
from pathlib import Path

import pytest

from hooks.connectors import lifecycle
from hooks.connectors.project_rules import read_rule
from tests.connectors.conftest import Homes

pytestmark = pytest.mark.unit

WHOLE = "[Rules of this repository]\n--- .claude/rules/a.md ---\nfirst\n\n--- .claude/rules/b.md ---\nsecond"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    rules = root / ".claude" / "rules"
    rules.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (rules / "b.md").write_text("second\n")
    (rules / "a.md").write_text("first\n")
    (rules / "README.md").write_text("about the rules")
    (tmp_path / "outside.md").write_text("private")
    (rules / "c.md").symlink_to(tmp_path / "outside.md")
    return root


@pytest.mark.feature("connector-project-rules")
@pytest.mark.parametrize("target", ["codex", "copilot"])
def test_a_harness_that_does_not_read_the_rules_gets_them_whole_and_again_when_they_change(
    target: str, home: Homes, repo: Path
) -> None:
    from hooks.targets import emitter

    banner = "=== CONNECTOR: project-rules ===\n"
    home({"project-rules": {"every": 1}}, target=target)
    lifecycle.start("one", str(repo))
    assert [text.partition("\n")[2] for _, text in emitter.drain_blocks()] == [banner + WHOLE]
    call = {"cwd": str(repo)}
    assert lifecycle.tool_call(call, "one") == []
    (repo / ".claude/rules/b.md").write_text("changed")
    assert lifecycle.tool_call(call, "one") == [("connector", banner + WHOLE.replace("second", "changed"))]
    lifecycle.compact("one", str(repo))
    assert len(lifecycle.tool_call(call, "one")) == 1


@pytest.mark.feature("connector-project-rules")
def test_claude_reads_the_rules_itself_so_the_connector_says_nothing(
    home: Homes, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home({"project-rules": {"every": 1}}, target="claude")
    lifecycle.start("one", str(repo))
    assert lifecycle.tool_call({"cwd": str(repo)}, "one") == []
    assert capsys.readouterr().out == ""


@pytest.mark.feature("connector-project-rules")
def test_the_tool_reads_a_rule_by_name_and_nothing_else(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(repo)
    assert json.loads(read_rule())["rules"] == ["a.md", "b.md"]
    assert json.loads(read_rule(name="a.md"))["text"] == "first\n"
    for name in ("c.md", "README.md", "../../../outside.md"):
        assert json.loads(read_rule(name=name))["success"] is False
