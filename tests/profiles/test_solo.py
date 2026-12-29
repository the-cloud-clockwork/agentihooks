"""A solo link brings one profile into one folder, keeps a record of it and takes back only what it made."""

import json
import os
import sys
from pathlib import Path

import pytest
import yaml

from scripts import entry
from scripts.profiles import solo, solo_links

SKILL = "---\nname: {name}\ndescription: a skill\n---\nbody\n"
CLAUDE_FILES = [
    ".claude/agents/helper.md",
    ".claude/commands/go.md",
    ".claude/rules/camera.md",
    ".claude/rules/content.md",
    ".claude/skills/film",
]
CODEX_FILES = [".agents/skills/codex-film", ".agents/skills/film"]


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    profile = root / "profiles" / "content"
    _write(profile / "profile.yml", "kind: overlay\nwears: [master]\nextends: [anton]\n")
    _write(profile / "CLAUDE.md", "the profile's own text\n")
    _write(profile / ".claude" / "skills" / "film" / "SKILL.md", SKILL.format(name="film"))
    _write(profile / ".claude" / "skills" / "empty" / "notes.md", "no skill here\n")
    _write(profile / ".codex" / "skills" / "codex-film" / "SKILL.md", SKILL.format(name="codex-film"))
    _write(profile / ".claude" / "agents" / "helper.md", "helper\n")
    _write(profile / ".claude" / "agents" / "README.md", "not an agent\n")
    _write(profile / ".claude" / "commands" / "go.md", "go\n")
    _write(profile / ".claude" / "rules" / "camera.md", "---\npaths: ['*.mov']\n---\ncamera\n")
    return root


@pytest.fixture
def agent(repo: Path) -> Path:
    folder = repo / "agents" / "alpha"
    folder.mkdir(parents=True)
    return folder


def _profile(repo: Path) -> str:
    return str(repo / "profiles" / "content")


def _tree(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): os.readlink(path) if path.is_symlink() else path.read_text()
        for path in sorted(folder.rglob("*"))
        if path.is_symlink() or path.is_file()
    }


def _placed(folder: Path) -> list[str]:
    return sorted(solo_links.read_record(folder).links)


def test_a_link_brings_every_kind_of_file_for_both_harnesses(repo: Path, agent: Path) -> None:
    solo.link(agent, _profile(repo))

    assert _placed(agent) == sorted([*CLAUDE_FILES, *CODEX_FILES])
    source = repo / "profiles" / "content"
    assert os.readlink(agent / ".claude/skills/film") == str(source / ".claude/skills/film")
    assert os.readlink(agent / ".agents/skills/codex-film") == str(source / ".codex/skills/codex-film")
    assert (agent / ".claude/agents/helper.md").is_symlink()


def test_rules_and_the_profile_text_are_real_files_because_claude_code_skips_a_rule_link_out_of_the_folder(
    repo: Path, agent: Path
) -> None:
    solo.link(agent, _profile(repo))

    for name, text in (
        ("camera.md", "---\npaths: ['*.mov']\n---\ncamera\n"),
        ("content.md", "the profile's own text\n"),
    ):
        path = agent / ".claude" / "rules" / name
        assert not path.is_symlink()
        assert path.read_text() == text


@pytest.mark.parametrize(("target", "files"), [("claude", CLAUDE_FILES), ("codex", CODEX_FILES)])
def test_a_target_narrows_the_link_and_stands_in_the_config(
    repo: Path, agent: Path, target: str, files: list[str]
) -> None:
    solo.link(agent, _profile(repo), target=target)

    assert _placed(agent) == sorted(files)
    config = yaml.safe_load((agent / solo.CONFIG).read_text())
    assert config == {"profiles": [{"path": "../../../profiles/content", "targets": [target]}]}


def test_linking_again_for_one_harness_takes_the_other_ones_links_out(repo: Path, agent: Path) -> None:
    solo.link(agent, _profile(repo))
    solo.link(agent, _profile(repo), target="claude")

    assert _placed(agent) == CLAUDE_FILES
    assert not (agent / ".agents").exists()


def test_unlink_leaves_the_folder_as_it_was(repo: Path, agent: Path) -> None:
    _write(agent / "CLAUDE.md", "the agent's own text\n")
    _write(agent / ".gitignore", "mine\n")
    _write(agent / ".claude" / "rules" / "own.md", "own\n")
    before = _tree(agent)

    solo.link(agent, _profile(repo))
    report = solo.unlink(agent, "content")

    assert len(report.dropped) == len(CLAUDE_FILES) + len(CODEX_FILES)
    assert _tree(agent) == before
    assert sorted(p.name for p in agent.iterdir()) == [".claude", ".gitignore", "CLAUDE.md"]


def test_unlink_removes_the_ignore_file_a_link_made(repo: Path, agent: Path) -> None:
    solo.link(agent, _profile(repo))
    solo.unlink(agent, "content")

    assert list(agent.iterdir()) == []


def test_unlink_leaves_a_file_changed_by_hand(repo: Path, agent: Path) -> None:
    solo.link(agent, _profile(repo))
    (agent / ".claude/rules/camera.md").write_text("changed here\n")

    report = solo.unlink(agent, "content")

    assert [link.at for link in report.left] == [".claude/rules/camera.md"]
    assert _tree(agent) == {".claude/rules/camera.md": "changed here\n"}


def test_a_clash_changes_nothing_and_names_every_file(repo: Path, agent: Path) -> None:
    _write(agent / ".claude" / "rules" / "camera.md", "own rule\n")
    _write(agent / ".claude" / "skills" / "film" / "SKILL.md", "own skill\n")
    before = _tree(agent)

    with pytest.raises(solo_links.SoloError) as refusal:
        solo.link(agent, _profile(repo))

    assert str(agent / ".claude/rules/camera.md") in str(refusal.value)
    assert str(agent / ".claude/skills/film") in str(refusal.value)
    assert _tree(agent) == before


def test_force_keeps_the_agents_file_and_unlink_brings_it_back(repo: Path, agent: Path) -> None:
    _write(agent / ".claude" / "rules" / "camera.md", "own rule\n")

    report = solo.link(agent, _profile(repo), force=True)
    assert (agent / report.backups[0]).read_text() == "own rule\n"
    assert "camera" in (agent / ".claude/rules/camera.md").read_text()

    (agent / ".claude/rules/camera.md").write_text("changed later\n")
    solo.link(agent, _profile(repo), force=True)
    solo.unlink(agent, "content")
    assert (agent / ".claude/rules/camera.md").read_text() == "own rule\n"


def test_a_link_made_by_hand_to_the_same_file_is_taken_over(repo: Path, agent: Path) -> None:
    skill = agent / ".claude" / "skills" / "film"
    skill.parent.mkdir(parents=True)
    skill.symlink_to("../../../../profiles/content/.claude/skills/film")

    solo.link(agent, _profile(repo))

    assert os.readlink(skill) == str(repo / "profiles/content/.claude/skills/film")
    solo.unlink(agent, "content")
    assert not os.path.lexists(skill)


def test_one_skill_folder_for_both_harnesses_gets_one_link(repo: Path, agent: Path) -> None:
    (agent / ".claude" / "skills").mkdir(parents=True)
    (agent / ".agents").mkdir()
    (agent / ".agents" / "skills").symlink_to("../.claude/skills")

    solo.link(agent, _profile(repo))

    assert _placed(agent) == sorted([*CLAUDE_FILES, ".claude/skills/codex-film"])


def test_a_folder_that_leads_outside_is_refused(repo: Path, agent: Path, tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    (agent / ".claude").mkdir()
    (agent / ".claude" / "skills").symlink_to(shared)

    with pytest.raises(solo_links.SoloError, match="outside"):
        solo.link(agent, _profile(repo))
    assert list(shared.iterdir()) == []


@pytest.mark.parametrize("folder", ["", ".claude", ".codex", ".agents/skills", ".agentihooks", ".."])
def test_a_folder_every_agent_reads_is_refused(repo: Path, folder: str) -> None:
    into = (Path.home() / folder).resolve()

    with pytest.raises(solo_links.SoloError, match="every agent"):
        solo.link(into, _profile(repo))


def test_a_harness_home_named_by_a_variable_is_refused(
    repo: Path, agent: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(agent))

    with pytest.raises(solo_links.SoloError, match="every agent"):
        solo.link(agent, _profile(repo))


def test_the_links_are_ignored_by_git_and_the_config_is_not(repo: Path, agent: Path) -> None:
    solo.link(agent, _profile(repo))

    lines = (agent / ".gitignore").read_text().splitlines()
    assert {f"/{at}" for at in [*CLAUDE_FILES, *CODEX_FILES, solo_links.RECORD]} <= set(lines)
    assert not any("config.yaml" in line for line in lines)


def test_no_ignore_file_outside_a_git_repository(repo: Path, tmp_path: Path) -> None:
    folder = tmp_path / "loose"
    folder.mkdir()

    solo.link(folder, _profile(repo))

    assert not (folder / ".gitignore").exists()
    assert yaml.safe_load((folder / solo.CONFIG).read_text()) == {"profiles": [{"path": _profile(repo)}]}


def test_init_here_applies_every_config_below_and_a_second_run_changes_nothing(repo: Path) -> None:
    for name in ("alpha", "beta"):
        _write(repo / "agents" / name / solo.CONFIG, "profiles:\n  - path: ../../../profiles/content\n")
    _write(repo / "node_modules" / "x" / solo.CONFIG, "profiles: [broken")

    first = solo.init_here(repo)
    second = solo.init_here(repo)

    assert [report.into.name for report in first] == ["alpha", "beta"]
    assert all(len(report.made) == len(CLAUDE_FILES) + len(CODEX_FILES) for report in first)
    assert all(not report.made and not report.dropped for report in second)


def test_init_here_follows_the_profile_and_the_config(repo: Path, agent: Path) -> None:
    solo.link(agent, _profile(repo))
    (repo / "profiles/content/.claude/rules/camera.md").write_text("new text\n")
    (repo / "profiles/content/.claude/agents/helper.md").unlink()

    solo.init_here(repo)
    assert (agent / ".claude/rules/camera.md").read_text() == "new text\n"
    assert not os.path.lexists(agent / ".claude/agents")

    (agent / solo.CONFIG).unlink()
    solo.init_here(repo)
    assert not (agent / ".claude").exists()


def test_init_here_changes_no_folder_when_one_cannot_be_applied(repo: Path) -> None:
    _write(repo / "agents" / "alpha" / solo.CONFIG, "profiles:\n  - ../../../profiles/content\n")
    _write(repo / "agents" / "beta" / solo.CONFIG, "profiles:\n  - ../nowhere\n")

    with pytest.raises(solo_links.SoloError, match="nothing was changed"):
        solo.init_here(repo)

    assert not (repo / "agents" / "alpha" / ".claude").exists()


def test_init_here_without_a_config_says_how_to_write_one(repo: Path) -> None:
    with pytest.raises(solo_links.SoloError, match="link-profile link PATH --solo"):
        solo.init_here(repo)


def test_a_known_name_is_resolved_by_the_installer(repo: Path, agent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.install._resolve_profile_dir", {"known": Path(_profile(repo))}.get)

    solo.link(agent, "known")

    assert yaml.safe_load((agent / solo.CONFIG).read_text()) == {"profiles": [{"name": "known"}]}
    assert (agent / ".claude/rules/known.md").is_file()
    with pytest.raises(solo_links.SoloError, match="nobody not found"):
        solo.link(agent, "nobody")


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("profiles: [x", "not valid YAML"),
        ("profiles: content", "must be a list"),
        ("- content", "must be a list"),
        ("profiles: [{targets: [claude]}]", "needs path or name"),
        ("profiles: [{name: a, extra: 1}]", "needs path or name"),
        ("profiles: [3]", "each profile is"),
        ("profiles: [{path: ../../../profiles/content, targets: [copilot]}]", "targets must name"),
        ("profiles: [../../../profiles/content, {path: ../../../profiles/content}]", "names a profile twice"),
    ],
)
def test_a_config_that_cannot_be_read_is_named(repo: Path, agent: Path, text: str, words: str) -> None:
    _write(agent / solo.CONFIG, text)

    with pytest.raises(solo_links.SoloError, match=words):
        solo.init_here(repo)


def test_two_profiles_with_one_skill_name_are_refused(repo: Path, agent: Path) -> None:
    _write(repo / "profiles" / "other" / ".claude" / "skills" / "film" / "SKILL.md", SKILL.format(name="film"))
    solo.link(agent, _profile(repo))
    before = _tree(agent)

    with pytest.raises(solo_links.SoloError, match="wanted twice"):
        solo.link(agent, str(repo / "profiles" / "other"))
    assert _tree(agent) == before


def test_unlinking_one_profile_keeps_the_other(repo: Path, agent: Path) -> None:
    _write(repo / "profiles" / "other" / "CLAUDE.md", "other text\n")
    solo.link(agent, _profile(repo))
    solo.link(agent, str(repo / "profiles" / "other"))

    solo.unlink(agent, "content")

    assert _placed(agent) == [".claude/rules/other.md"]
    with pytest.raises(solo_links.SoloError, match="no solo link"):
        solo.unlink(agent, "content")


def test_a_broken_record_is_named(repo: Path, agent: Path) -> None:
    _write(agent / solo_links.RECORD, json.dumps({"links": [{"odd": 1}]}))

    with pytest.raises(solo_links.SoloError, match="not a readable record"):
        solo.link(agent, _profile(repo))


def _run(monkeypatch: pytest.MonkeyPatch, *argv: str) -> object:
    monkeypatch.setattr(sys, "argv", ["agentihooks", *argv])
    with pytest.raises(SystemExit) as end:
        entry.main()
    return end.value.code


def test_the_command_runs_in_an_agent_session_and_leaves_the_global_state_alone(
    repo: Path, agent: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "some-swarm")
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "engineer")
    before = _tree(Path.home())
    monkeypatch.chdir(agent)

    assert _run(monkeypatch, "link-profile", "link", "../../profiles/content", "--solo") == 0
    assert _run(monkeypatch, "link-profile", "list", "--solo") == 0
    assert ".claude/rules/camera.md written from" in capsys.readouterr().out
    monkeypatch.chdir(repo)
    assert _run(monkeypatch, "init", "--here") == 0
    assert _run(monkeypatch, "link-profile", "unlink", "content", "--solo", "--into", str(agent)) == 0

    assert list(agent.iterdir()) == []
    assert _tree(Path.home()) == before


def test_the_command_prints_a_refusal_and_exits_with_an_error(
    repo: Path, agent: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(agent)

    assert _run(monkeypatch, "link-profile", "link", "--solo") == 1
    assert _run(monkeypatch, "link-profile", "unlink", "content", "--solo") == 1
    assert _run(monkeypatch, "link-profile", "list", "--solo", "--into", "nowhere") == 1
    assert capsys.readouterr().err.count("ERROR: ") == 3


def test_the_list_names_what_no_longer_matches(repo: Path, agent: Path, capsys: pytest.CaptureFixture[str]) -> None:
    solo.link(agent, _profile(repo))
    (repo / "profiles/content/.claude/rules/camera.md").write_text("new text\n")
    (repo / "profiles/content/.claude/commands/go.md").unlink()
    (agent / ".claude/agents/helper.md").unlink()
    (agent / ".claude/rules/content.md").write_text("changed here\n")

    solo._list(agent)

    lines = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()}
    assert lines[".claude/rules/camera.md"].endswith("[OUTDATED]")
    assert lines[".claude/commands/go.md"].endswith("[SOURCE MISSING]")
    assert lines[".claude/agents/helper.md"].endswith("[MISSING]")
    assert lines[".claude/rules/content.md"].endswith("[CHANGED BY HAND]")
    assert not lines[".claude/skills/film"].endswith("]")


@pytest.mark.parametrize(
    ("argv", "taken"),
    [
        (["link-profile", "link", "x", "--solo"], True),
        (["init", "--here"], True),
        (["link-profile", "link", "x"], False),
        (["init", "--profile", "x"], False),
        (["claude", "--here"], False),
    ],
)
def test_only_the_solo_forms_leave_the_installers_command_line(argv: list[str], taken: bool) -> None:
    assert solo.takes(argv) is taken
