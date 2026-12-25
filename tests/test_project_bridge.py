"""Project bridge — repo discovery and the repo skills root it links for Codex."""

import os
import subprocess
from pathlib import Path

import pytest

from hooks.context import project_bridge
from hooks.targets import emitter


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    (root / ".claude" / "rules").mkdir(parents=True)
    (root / ".claude" / "skills" / "demo").mkdir(parents=True)
    (root / ".claude" / "rules" / "b-second.md").write_text("second body")
    (root / ".claude" / "rules" / "a-first.md").write_text("first body")
    _git("init", "-q", cwd=root)
    return root


class TestRepoRoot:
    def test_git_repo_with_claude_dir(self, repo):
        assert project_bridge._repo_root(str(repo)) == repo

    def test_subdirectory_resolves_to_root(self, repo):
        sub = repo / "src" / "deep"
        sub.mkdir(parents=True)
        assert project_bridge._repo_root(str(sub)) == repo

    def test_non_git_dir_walks_up_to_claude(self, tmp_path):
        root = tmp_path / "plain"
        (root / ".claude").mkdir(parents=True)
        sub = root / "a" / "b"
        sub.mkdir(parents=True)
        assert project_bridge._repo_root(str(sub)) == root

    def test_no_claude_anywhere(self, tmp_path):
        bare = tmp_path / "bare"
        bare.mkdir()
        assert project_bridge._repo_root(str(bare)) is None

    def test_missing_cwd(self):
        assert project_bridge._repo_root("/nonexistent/path/xyz") is None


class TestSkillsRoot:
    def test_creates_relative_symlink(self, repo):
        project_bridge.ensure_skills_root(repo)
        link = repo / ".agents" / "skills"
        assert link.is_symlink()
        assert os.readlink(link) == "../.claude/skills"
        assert (link / "demo").is_dir()

    def test_idempotent(self, repo):
        project_bridge.ensure_skills_root(repo)
        project_bridge.ensure_skills_root(repo)
        assert os.readlink(repo / ".agents" / "skills") == "../.claude/skills"

    def test_refuses_to_replace_a_real_directory(self, repo):
        real = repo / ".agents" / "skills"
        real.mkdir(parents=True)
        (real / "operator-skill").mkdir()
        project_bridge.ensure_skills_root(repo)
        assert not real.is_symlink()
        assert (real / "operator-skill").is_dir()

    def test_no_claude_skills_is_a_noop(self, tmp_path):
        root = tmp_path / "norules"
        (root / ".claude").mkdir(parents=True)
        project_bridge.ensure_skills_root(root)
        assert not (root / ".agents").exists()

    def test_excluded_locally_not_via_gitignore(self, repo):
        project_bridge.ensure_skills_root(repo)
        exclude = repo / ".git" / "info" / "exclude"
        assert "/.agents/" in exclude.read_text().split("\n")
        assert not (repo / ".gitignore").exists()

    def test_exclude_entry_written_once(self, repo):
        project_bridge.ensure_skills_root(repo)
        (repo / ".agents" / "skills").unlink()
        project_bridge.ensure_skills_root(repo)
        exclude = (repo / ".git" / "info" / "exclude").read_text()
        assert exclude.count("/.agents/") == 1

    def test_worktree_excludes_into_the_common_git_dir(self, repo, tmp_path):
        _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init", cwd=repo)
        wt = tmp_path / "wt"
        _git("worktree", "add", "-q", str(wt), "-b", "side", cwd=repo)
        (wt / ".claude" / "skills").mkdir(parents=True, exist_ok=True)
        project_bridge.ensure_skills_root(wt)
        assert "/.agents/" in (repo / ".git" / "info" / "exclude").read_text()


@pytest.mark.feature("codex-repo-skills-link")
@pytest.mark.parametrize(("target", "linked"), [("claude", False), ("codex", True), ("copilot", False)])
def test_only_codex_gets_the_skills_link_and_no_target_gets_text(
    target: str, linked: bool, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    emitter.drain()
    project_bridge.link_repo_skills(str(repo))
    assert (repo / ".agents" / "skills").is_symlink() is linked
    assert capsys.readouterr().out == ""
    assert emitter.drain_blocks() == []


@pytest.mark.feature("codex-repo-skills-link")
def test_a_folder_outside_a_claude_repo_gets_no_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    bare = tmp_path / "bare"
    bare.mkdir()
    project_bridge.link_repo_skills(str(bare))
    assert list(bare.iterdir()) == []
