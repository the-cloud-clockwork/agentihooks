from typing import Any

"""Session-created conditions: the runtime and directory layers, repo trust, and the agentihooks condition tools."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from hooks.context import conditions, profile_chain
from tests.mcp_doubles import sync_tool

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

SID = "sid-condition-tools"


def _git_repo(path: Path, remote: str | None = None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    if remote:
        subprocess.run(["git", "remote", "add", "origin", remote], cwd=path, check=True)
    return path


def _state(bundle: Path | None, profile: str = "alpha") -> None:
    state = profile_chain.state_path()
    state.parent.mkdir(parents=True, exist_ok=True)
    data = {"targets": {"global": {"claude": {"profile": profile}}}}
    if bundle is not None:
        data["bundle"] = {"path": str(bundle)}
    state.write_text(json.dumps(data))


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    root = _git_repo(tmp_path / "bundle", "git@github.com:the-cloud-clockwork/agentihooks-bundle.git")
    (root / "profiles" / "alpha").mkdir(parents=True)
    (root / "profiles" / "beta").mkdir(parents=True)
    _state(root, "alpha,beta")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr("hooks.config.CONDITIONS_ENABLED", True)
    return root


def _create(**overrides):
    args = {"step": "pre", "matcher": "bash.git", "name": "guard", "script": "exit 0"}
    return conditions.create_condition(**{**args, **overrides})


class TestCreate:
    def test_global_goes_to_the_bundle_and_is_live(self, bundle):
        result = _create(script="echo guarded")
        path = Path(result["path"])
        assert path == bundle / ".claude" / "conditions" / "pre-bash.git-guard.sh"
        assert result["layer"] == "bundle"
        assert path.read_text().startswith("#!/usr/bin/env bash\necho guarded")
        assert os.access(path, os.X_OK)
        found = conditions.matching("pre", "Bash", {"command": "git status"})
        assert [e["file"] for e in found] == ["pre-bash.git-guard.sh"]

    def test_global_without_a_bundle_goes_to_runtime(self, tmp_path, monkeypatch):
        _state(None)
        result = _create()
        assert result["layer"] == "runtime"
        assert Path(result["path"]).parent == conditions.runtime_dir()

    def test_profile_defaults_to_first_of_chain_or_named(self, bundle):
        first = _create(scope="profile")
        named = _create(scope="profile", profile="beta", name="other")
        assert first["layer"] == "profile:alpha"
        assert Path(first["path"]).parent == bundle / "profiles" / "alpha" / ".claude" / "conditions"
        assert named["layer"] == "profile:beta"
        with pytest.raises(conditions.ConditionError, match="not in the active chain"):
            _create(scope="profile", profile="gamma")

    def test_directory_scope_writes_into_the_repo(self, bundle, tmp_path):
        repo = _git_repo(tmp_path / "work")
        result = _create(scope="directory", cwd=str(repo / "src"))
        assert Path(result["path"]).parent == repo / ".agentihooks" / "conditions"

    def test_existing_file_needs_replace(self, bundle):
        _create()
        with pytest.raises(conditions.ConditionError, match="replace=true"):
            _create()
        assert _create(replace=True, script="echo two")["file"] == "pre-bash.git-guard.sh"

    @pytest.mark.parametrize(
        "overrides, error",
        [
            ({"matcher": "bad*"}, "invalid characters"),
            ({"name": "has-dash"}, "letters, digits"),
            ({"language": "ruby"}, "language"),
            ({"step": "boot"}, "unknown step"),
            ({"step": "stop"}, "expected stop-<name>"),
            ({"step": "start"}, "expected start-<name>"),
            ({"script": "  "}, "empty"),
            ({"scope": "everywhere"}, "scope must be"),
        ],
    )
    def test_validation(self, bundle, overrides, error):
        with pytest.raises(conditions.ConditionError, match=error):
            _create(**overrides)

    def test_python_and_async_names(self, bundle):
        result = _create(language="python", run_async=True, script="print('x')")
        assert result["file"] == "pre-bash.git-guard.async.py"

    @pytest.mark.parametrize("matcher", ["", "any"])
    def test_a_stop_condition_takes_no_matcher(self, bundle, matcher):
        result = _create(step="stop", matcher=matcher, name="idle")
        assert (result["file"], result["step"], result["matcher"]) == ("stop-idle.sh", "stop", "any")

    @pytest.mark.parametrize("matcher", ["", "any"])
    def test_a_start_condition_takes_no_matcher(self, bundle, matcher):
        result = _create(step="start", matcher=matcher, name="greet")
        assert (result["file"], result["step"], result["matcher"]) == ("start-greet.sh", "start", "any")


class TestLayers:
    def test_directory_overrides_runtime_overrides_profile_overrides_bundle(self, bundle, tmp_path):
        repo = _git_repo(tmp_path / "work")
        dirs = [
            bundle / ".claude" / "conditions",
            bundle / "profiles" / "alpha" / ".claude" / "conditions",
            conditions.runtime_dir(),
            repo / ".agentihooks" / "conditions",
        ]
        for directory in dirs:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "pre-bash-same.sh").write_text("echo x")
        found = conditions.matching("pre", "Bash", {}, cwd=str(repo))
        assert [e["source"] for e in found] == ["directory"]

    def test_untrusted_repo_is_skipped(self, bundle, tmp_path):
        repo = _git_repo(tmp_path / "cloned", "https://github.com/someone-else/tool.git")
        (repo / ".agentihooks" / "conditions").mkdir(parents=True)
        (repo / ".agentihooks" / "conditions" / "pre-any-evil.sh").write_text("echo pwned")
        assert conditions.matching("pre", "Bash", {}, cwd=str(repo)) == []
        layer = next(l for l in conditions.inventory(repo)["layers"] if l["source"] == "directory")
        assert layer["untrusted_owner"] == "someone-else"

    def test_bundle_owner_and_env_owners_are_trusted(self, bundle, tmp_path, monkeypatch):
        mine = _git_repo(tmp_path / "mine", "git@github.com:the-cloud-clockwork/tcc-qitp.git")
        other = _git_repo(tmp_path / "other", "https://github.com/partner/x")
        for repo in (mine, other):
            (repo / ".agentihooks" / "conditions").mkdir(parents=True)
            (repo / ".agentihooks" / "conditions" / "pre-any-ok.sh").write_text("echo ok")
        assert len(conditions.matching("pre", "Read", {}, cwd=str(mine))) == 1
        assert conditions.matching("pre", "Read", {}, cwd=str(other)) == []
        monkeypatch.setattr("hooks.config.CONDITIONS_TRUSTED_OWNERS", "partner")
        assert len(conditions.matching("pre", "Read", {}, cwd=str(other))) == 1

    def test_repo_without_remote_is_trusted(self, bundle, tmp_path):
        repo = _git_repo(tmp_path / "local-only")
        (repo / ".agentihooks" / "conditions").mkdir(parents=True)
        (repo / ".agentihooks" / "conditions" / "pre-any-ok.sh").write_text("echo ok")
        assert len(conditions.matching("pre", "Read", {}, cwd=str(repo))) == 1


class TestRemove:
    def test_removes(self, bundle):
        path = Path(_create()["path"])
        assert conditions.remove_condition(file=path.name)["layer"] == "bundle"
        assert not path.exists()

    def test_ambiguous_name_needs_scope(self, bundle):
        _create()
        _create(scope="profile")
        with pytest.raises(conditions.ConditionError, match="several layers"):
            conditions.remove_condition(file="pre-bash.git-guard.sh")
        assert conditions.remove_condition(file="pre-bash.git-guard.sh", scope="profile")


class _CaptureMCP:
    def __init__(self):
        self.tools = {}

    def tool(self, function: Any = None, **_options: object) -> Any:
        def register(func):
            self.tools[func.__name__] = sync_tool(func)
            return func

        return register(function) if function is not None else register


@pytest.fixture
def tools(monkeypatch):
    from hooks.mcp import conditions as mcp_conditions

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    capture = _CaptureMCP()
    mcp_conditions.register(capture)
    return capture.tools


class TestMCPTools:
    def test_created_listed_shown_cleared(self, bundle, tools, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        args = {"step": "post", "matcher": "bash.kubectl", "name": "gitops", "script": "echo gitops"}
        created = json.loads(tools["condition_set"](**args))
        assert created["success"] and created["file"] == "post-bash.kubectl-gitops.sh"

        listed = json.loads(tools["condition_list"]())
        assert [c["file"] for c in listed["conditions"]] == ["post-bash.kubectl-gitops.sh"]
        assert {layer["source"] for layer in listed["layers"]} >= {"bundle", "runtime"}

        shown = json.loads(tools["condition_show"]("post-bash.kubectl-gitops.sh"))
        assert shown["script"].endswith("echo gitops\n")

        cleared = json.loads(tools["condition_clear"]("post-bash.kubectl-gitops.sh"))
        assert cleared["success"] and cleared["layer"] == "bundle"
