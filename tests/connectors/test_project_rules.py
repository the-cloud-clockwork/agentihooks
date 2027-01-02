"""The project rules connector: the project banner, only where the harness does not load the project tree itself."""

import json
import re
import subprocess
from pathlib import Path

import pytest

from hooks import config
from hooks.connectors import host, lifecycle
from hooks.connectors.contract import Event
from hooks.connectors.project_rules import connector
from hooks.targets import emitter
from tests.connectors.conftest import Homes

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

TITLE = "=== CONNECTOR: project-rules ===\n"
WHOLE = "RULES IMPORTANT!! (HARD FLOOR) !!\n\n--- .claude/rules/a.md ---\nfirst\n\n--- .claude/rules/b.md ---\nsecond\n"


def _told() -> list[str]:
    return [text.partition("\n")[2] for _, text in emitter.drain_blocks()]


def _remember(monkeypatch: pytest.MonkeyPatch, claude: Path, root: Path, text: str) -> Path:
    """Claude's project memory for this folder, kept in a Claude home of its own."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    file = claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root)) / "memory" / "MEMORY.md"
    file.parent.mkdir(parents=True)
    file.write_text(text)
    return file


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
    home({"project-rules": {"every": 1}}, target=target)
    lifecycle.start("one", str(repo))
    assert _told() == [TITLE + WHOLE]
    call = {"cwd": str(repo)}
    assert lifecycle.tool_call(call, "one") == []
    (repo / ".claude/rules/b.md").write_text("changed")
    assert lifecycle.tool_call(call, "one") == [("connector", TITLE + WHOLE.replace("second", "changed"))]
    lifecycle.compact("one", str(repo))
    assert len(lifecycle.tool_call(call, "one")) == 1


@pytest.mark.feature("connector-project-rules")
def test_the_banner_comes_once_at_the_start_and_once_after_a_compaction_never_on_a_count(
    home: Homes, repo: Path
) -> None:
    home({"project-rules": {}}, target="codex")
    call = {"cwd": str(repo)}
    lifecycle.start("one", str(repo))
    assert _told() == [TITLE + WHOLE]
    (repo / ".claude/rules/b.md").write_text("changed")
    assert [lifecycle.tool_call(call, "one") for _ in range(45)] == [[]] * 45
    lifecycle.compact("one", str(repo))
    after = [lifecycle.tool_call(call, "one") for _ in range(45)]
    assert after == [[("connector", TITLE + WHOLE.replace("second", "changed"))], *[[]] * 44]


@pytest.mark.feature("connector-project-rules")
def test_a_start_after_a_compaction_is_not_told_twice(home: Homes, repo: Path) -> None:
    home({"project-rules": {}}, target="codex")
    lifecycle.compact("one", str(repo))
    lifecycle.start("one", str(repo))
    assert _told() == [TITLE + WHOLE]
    assert [lifecycle.tool_call({"cwd": str(repo)}, "one") for _ in range(3)] == [[]] * 3


@pytest.mark.feature("connector-project-rules")
def test_the_project_memory_follows_the_rules(
    home: Homes, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home({"project-rules": {}}, target="codex")
    _remember(monkeypatch, tmp_path / "claude", repo, "remember this\n")
    lifecycle.start("one", str(repo))
    assert _told() == [f"{TITLE}{WHOLE}\n--- project memory ---\nremember this\n"]


@pytest.mark.feature("connector-project-rules")
@pytest.mark.parametrize(("size", "chars"), [(0, 12_000), (500, 500)])
def test_the_banner_keeps_to_the_size_of_its_setting(
    size: int, chars: int, home: Homes, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "PROJECT_BRIDGE_MAX_BYTES", size)
    home({"project-rules": {}}, target="codex")
    (repo / ".claude/rules/a.md").write_text("x" * 20_000)
    lifecycle.start("one", str(repo))
    (said,) = _told()
    assert chars - 100 < len(said) <= chars


@pytest.mark.feature("connector-project-rules")
def test_the_connector_states_its_name_prefix_and_cadence() -> None:
    made = connector()
    cadence = made.cadence()
    assert (made.name, made.settings_prefix) == ("project-rules", "PROJECT_BRIDGE_")
    assert (cadence.every, cadence.on_compact, cadence.max_chars) == (None, True, 12_000)
    assert made.prompt(Event("prompt", "one", "/w", "codex", "hello")) == []


@pytest.mark.feature("connector-project-rules")
def test_the_status_names_root_rule_count_and_memory_file(
    home: Homes, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = home({"project-rules": {}}, target="codex")
    (repo / "deep").mkdir()
    bare = tmp_path / "bare"
    bare.mkdir()

    def said(folder: Path) -> dict[str, object]:
        status = host.status(host.Caller(root, "", str(folder), "codex"), "project-rules")["status"]
        return {name: status[name] for name in ("root", "count", "memory")}

    assert said(repo) == {"root": str(repo), "count": 2, "memory": ""}
    memory = _remember(monkeypatch, tmp_path / "claude", repo, "remember this")
    assert said(repo / "deep") == {"root": str(repo), "count": 2, "memory": str(memory)}
    assert said(bare) == {"root": "", "count": 0, "memory": ""}
    status = host.status(host.Caller(root, "", str(repo), "codex"), "project-rules")["status"]
    assert status["settings"] == {"PROJECT_BRIDGE_ENABLED": True, "PROJECT_BRIDGE_MAX_BYTES": 0}


@pytest.mark.feature("codex-repo-skills-link")
@pytest.mark.parametrize(("target", "linked"), [("claude", False), ("codex", True), ("copilot", False)])
def test_a_connector_start_links_the_repository_skills_for_the_harness_of_its_event(
    target: str, linked: bool, home: Homes, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = home({"project-rules": {}}, target="copilot" if linked else "codex")
    (repo / ".claude/skills/demo").mkdir(parents=True)
    host.ask(host.Caller(root, "one", str(repo), target), "start", ["project-rules"])
    assert (repo / ".agents/skills").is_symlink() is linked


@pytest.mark.feature("codex-repo-skills-link")
def test_the_project_bridge_switch_turns_off_the_banner_and_the_link(
    home: Homes, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "PROJECT_BRIDGE_ENABLED", False)
    home({"project-rules": {}}, target="codex")
    (repo / ".claude/skills/demo").mkdir(parents=True)
    lifecycle.start("one", str(repo))
    assert _told() == []
    assert not (repo / ".agents").exists()


@pytest.mark.feature("connector-project-rules")
def test_the_home_folder_is_no_repository(
    home: Homes, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home({"project-rules": {}}, target="codex")
    person = tmp_path / "person"
    (person / ".claude/rules").mkdir(parents=True)
    (person / ".claude/rules/own.md").write_text("a rule of the person")
    (person / "notes").mkdir()
    monkeypatch.setattr(Path, "home", lambda: person)
    lifecycle.start("one", str(person / "notes"))
    assert _told() == []


@pytest.mark.feature("connector-project-rules")
def test_claude_reads_the_rules_itself_so_the_connector_says_nothing(
    home: Homes, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home({"project-rules": {"every": 1}}, target="claude")
    lifecycle.start("one", str(repo))
    assert lifecycle.tool_call({"cwd": str(repo)}, "one") == []
    assert capsys.readouterr().out == ""


@pytest.mark.feature("connector-project-rules")
def test_a_rule_is_read_by_name_and_nothing_else(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp.exceptions import ResourceError

    from hooks.connectors.project_rules import rule_resource, rules_resource

    monkeypatch.chdir(repo)
    assert json.loads(rules_resource())["addresses"] == ["project://rules/a.md", "project://rules/b.md"]
    assert rule_resource("a.md") == "first\n"
    for name in ("c.md", "README.md", "../../../outside.md"):
        with pytest.raises(ResourceError, match=r"no rule .*; there are: a\.md, b\.md"):
            rule_resource(name)
