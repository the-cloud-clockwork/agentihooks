"""Conditions a hive never loads: the local only listing and the hive refusal of runtime store writes."""

import argparse
import json
import subprocess
from pathlib import Path

import pytest

from hooks.context import conditions, profile_chain
from scripts import conditions_cli, install
from tests.test_condition_tools import _create, _state

pytestmark = pytest.mark.unit

CONDITION = "#!/usr/bin/env bash\nexit 0\n"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _commit(root: Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-q", "-m", message)


def _write(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(CONDITION)
    path.chmod(0o755)
    return path


def _check(capsys: pytest.CaptureFixture[str], step: str | None = None) -> tuple[int, str]:
    args = argparse.Namespace(action="list", step=step, tool="", bash_command="", local_only=True)
    try:
        install._cmd_conditions(args)
    except SystemExit as exit_:
        return int(exit_.code or 0), capsys.readouterr().out
    return 0, capsys.readouterr().out


def _share(bundle: Path, shared: Path) -> None:
    state = profile_chain.state_path()
    data = json.loads(state.read_text())
    data["shared_bundle"] = {"path": str(shared)}
    state.write_text(json.dumps(data))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr("hooks.config.CONDITIONS_ENABLED", True)
    return tmp_path


@pytest.fixture
def pushed_bundle(home: Path) -> Path:
    remote = home / "remote.git"
    _git(home, "init", "-q", "--bare", str(remote))
    root = home / "bundle"
    root.mkdir()
    _git(root, "init", "-q", "-b", "dev")
    _git(root, "remote", "add", "origin", str(remote))
    _write(root / ".claude" / "conditions", "pre-bash-pushed.sh")
    _commit(root, "seed")
    _git(root, "push", "-q", "origin", "dev")
    (root / "profiles" / "alpha").mkdir(parents=True)
    _state(root)
    return root


class TestRuntimeFallbackWithoutAHive:
    @pytest.mark.feature("conditions-local-only-detected")
    def test_global_without_a_bundle_or_hive_lands_in_the_runtime_store(self, home: Path) -> None:
        _state(None)
        result = _create()
        assert result["layer"] == "runtime"
        assert Path(result["path"]).parent == conditions.runtime_dir()

    @pytest.mark.feature("conditions-local-only-detected")
    def test_clearing_a_global_condition_works_with_a_hive_set(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _state(None)
        created = _create()
        monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "hive-001")
        removed = conditions.remove_condition(file=created["file"], scope="global")
        assert removed == {"removed": created["path"], "layer": "runtime"}


class TestHiveRefusal:
    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_global_write_with_a_hive_and_no_bundle_is_refused(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _state(None)
        monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "hive-001")
        with pytest.raises(conditions.ConditionError, match="agentihooks init --bundle"):
            _create()
        assert not list(conditions.runtime_dir().glob("pre-*"))

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_saved_hive_env_counts_as_a_configured_hive(self, home: Path) -> None:
        from hooks.config import AGENTIHOOKS_HOME

        AGENTIHOOKS_HOME.mkdir(parents=True, exist_ok=True)
        (AGENTIHOOKS_HOME / "hive.env").touch()
        assert conditions.hive_configured()

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_seeded_hive_id_counts_as_a_configured_hive(self, home: Path) -> None:
        from hooks.config import AGENTIHOOKS_HOME

        AGENTIHOOKS_HOME.mkdir(parents=True, exist_ok=True)
        (AGENTIHOOKS_HOME / "installation.json").write_text('{"installation_id": "i", "hive_id": "hive-003"}')
        assert conditions.hive_configured()

    @pytest.mark.feature("conditions-local-only-detected")
    def test_an_installation_without_a_hive_id_is_not_a_hive(self, home: Path) -> None:
        from hooks.config import AGENTIHOOKS_HOME

        AGENTIHOOKS_HOME.mkdir(parents=True, exist_ok=True)
        (AGENTIHOOKS_HOME / "installation.json").write_text('{"installation_id": "i"}')
        assert not conditions.hive_configured()

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_malformed_seeded_hive_id_is_not_a_hive(self, home: Path) -> None:
        from hooks.config import AGENTIHOOKS_HOME

        AGENTIHOOKS_HOME.mkdir(parents=True, exist_ok=True)
        (AGENTIHOOKS_HOME / "installation.json").write_text('{"installation_id": "i", "hive_id": "../bad id"}')
        assert not conditions.hive_configured()

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_shared_scope_write_with_a_hive_is_refused(
        self, pushed_bundle: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shared = pushed_bundle.parent / "shared"
        (shared / ".claude" / "conditions").mkdir(parents=True)
        _share(pushed_bundle, shared)
        monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "hive-001")
        with pytest.raises(conditions.ConditionError, match="shared or user bundle"):
            _create(scope="shared")
        assert not list((shared / ".claude" / "conditions").iterdir())

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_swarm_hive_id_counts_as_a_configured_hive(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SWARM_HIVE_ID", "hive-002")
        assert conditions.hive_configured()

    @pytest.mark.feature("conditions-local-only-detected")
    def test_no_hive_settings_means_no_hive(self, home: Path) -> None:
        assert not conditions.hive_configured()

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_global_write_with_a_hive_and_a_bundle_goes_to_the_bundle(
        self, pushed_bundle: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", "https://hive.example")
        result = _create()
        assert result["layer"] == "bundle"


class TestLocalOnlyListing:
    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_runtime_condition_is_listed_and_fails_the_check(
        self, home: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _state(None)
        path = _write(conditions.runtime_dir(), "pre-bash-local.sh")
        listed = conditions.local_only(conditions.inventory(home))
        assert [(e["path"], e["source"]) for e in listed] == [(str(path), "runtime")]
        code, out = _check(capsys)
        assert code == 1
        assert str(path) in out

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_committed_and_pushed_bundle_condition_passes(
        self, pushed_bundle: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert conditions.local_only(conditions.inventory(pushed_bundle.parent)) == []
        code, out = _check(capsys)
        assert code == 0
        assert "No local only conditions" in out

    @pytest.mark.feature("conditions-local-only-detected")
    def test_the_command_refuses_a_step_filter_with_local_only(
        self, pushed_bundle: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert _check(capsys, step="pre")[0] == 2

    @pytest.mark.feature("conditions-local-only-detected")
    def test_an_uncommitted_bundle_condition_is_listed(
        self, pushed_bundle: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        path = _write(pushed_bundle / ".claude" / "conditions", "pre-bash-fresh.sh")
        listed = conditions.local_only(conditions.inventory(pushed_bundle.parent))
        assert [(e["path"], e["reason"]) for e in listed] == [(str(path), "not committed")]
        assert _check(capsys)[0] == 1

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_modified_bundle_condition_is_listed(self, pushed_bundle: Path) -> None:
        path = pushed_bundle / ".claude" / "conditions" / "pre-bash-pushed.sh"
        path.write_text(CONDITION + "true\n")
        listed = conditions.local_only(conditions.inventory(pushed_bundle.parent))
        assert [(e["path"], e["reason"]) for e in listed] == [(str(path), "uncommitted changes")]

    @pytest.mark.feature("conditions-local-only-detected")
    def test_an_unpushed_bundle_condition_is_listed(self, pushed_bundle: Path) -> None:
        path = _write(pushed_bundle / ".claude" / "conditions", "pre-bash-later.sh")
        _commit(pushed_bundle, "later")
        listed = conditions.local_only(conditions.inventory(pushed_bundle.parent))
        assert [(e["path"], e["reason"]) for e in listed] == [(str(path), "not pushed to the default branch")]

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_condition_pushed_only_to_a_feature_branch_is_listed(self, pushed_bundle: Path) -> None:
        _git(pushed_bundle, "checkout", "-q", "-b", "feature")
        path = _write(pushed_bundle / ".claude" / "conditions", "pre-bash-feature.sh")
        _commit(pushed_bundle, "feature")
        _git(pushed_bundle, "push", "-q", "origin", "feature")
        listed = conditions.local_only(conditions.inventory(pushed_bundle.parent))
        assert [(e["path"], e["reason"]) for e in listed] == [(str(path), "not pushed to the default branch")]

    @pytest.mark.feature("conditions-local-only-detected")
    def test_an_unpushed_commit_restoring_the_pushed_content_is_listed(self, pushed_bundle: Path) -> None:
        path = pushed_bundle / ".claude" / "conditions" / "pre-bash-pushed.sh"
        path.write_text(CONDITION + "true\n")
        _commit(pushed_bundle, "change")
        path.write_text(CONDITION)
        _commit(pushed_bundle, "restore")
        listed = conditions.local_only(conditions.inventory(pushed_bundle.parent))
        assert [(e["path"], e["reason"]) for e in listed] == [(str(path), "not pushed to the default branch")]

    @pytest.mark.feature("conditions-local-only-detected")
    def test_profiles_count_only_inside_the_root_bundle_repo(self, pushed_bundle: Path) -> None:
        inside = pushed_bundle / "profiles" / "alpha" / ".claude" / "conditions" / "pre-bash-a.sh"
        outside = pushed_bundle.parent / "linked" / "beta" / ".claude" / "conditions" / "pre-bash-b.sh"
        assert conditions._layer_reason("profile:alpha", inside) == ""
        assert conditions._layer_reason("profile:beta", outside) == "linked profile"
        assert conditions._layer_reason("directory", outside) == ""

    @pytest.mark.feature("conditions-local-only-detected")
    def test_repo_files_outside_git_or_without_origin_are_named(self, home: Path) -> None:
        loose = _write(home / "loose", "pre-bash-loose.sh")
        assert conditions._git_reason(loose) == "not in a git checkout"
        repo = home / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "dev")
        kept = _write(repo / ".agentihooks" / "conditions", "pre-bash-kept.sh")
        _commit(repo, "seed")
        assert conditions._git_reason(kept) == "no default branch on origin"

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_pushed_condition_is_listed_when_git_cannot_run(
        self, pushed_bundle: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        found = conditions.inventory(pushed_bundle.parent)
        assert conditions.local_only(found) == []
        monkeypatch.setenv("PATH", str(pushed_bundle / "profiles"))
        assert [e["reason"] for e in conditions.local_only(found)] == ["not in a git checkout"]

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_pushed_shared_bundle_condition_is_listed(self, pushed_bundle: Path) -> None:
        shared = pushed_bundle.parent / "shared"
        path = _write(shared / ".claude" / "conditions", "pre-bash-shared.sh")
        _share(pushed_bundle, shared)
        listed = conditions.local_only(conditions.inventory(pushed_bundle.parent))
        assert [(e["path"], e["reason"]) for e in listed] == [(str(path), "shared bundle")]


class TestCommand:
    @pytest.mark.feature("conditions-local-only-detected")
    def test_the_local_only_option_parses_and_defaults_off(self) -> None:
        parser = argparse.ArgumentParser()
        conditions_cli.add_arguments(parser)
        assert parser.parse_args(["list", "--local-only"]).local_only is True
        assert parser.parse_args(["list"]).local_only is False
        assert parser.parse_args(["--local-only"]).action == "list"

    @pytest.mark.feature("conditions-local-only-detected")
    def test_the_report_names_each_condition_and_returns_one(self, capsys: pytest.CaptureFixture[str]) -> None:
        listed = [{"source": "runtime", "reason": "runtime store", "path": "/home/x/conditions/pre-bash-a.sh"}]
        assert conditions_cli.report(listed) == 1
        lines = capsys.readouterr().out.splitlines()
        assert lines[0].startswith("Local only conditions: 1 ")
        assert lines[1].split() == ["runtime", "runtime", "store", "/home/x/conditions/pre-bash-a.sh"]

    @pytest.mark.feature("conditions-local-only-detected")
    def test_local_only_refuses_the_step_and_tool_filters(self, capsys: pytest.CaptureFixture[str]) -> None:
        parser = argparse.ArgumentParser()
        conditions_cli.add_arguments(parser)
        for extra in (["--step", "pre"], ["--tool", "Bash"], ["--tool", "Bash", "--command", "ls"]):
            args = parser.parse_args(["--local-only", *extra])
            assert conditions_cli.run_local_only(args, []) == 2
            assert capsys.readouterr().err == (
                "--local-only lists every step and tool; drop --step, --tool and --command\n"
            )
        assert conditions_cli.run_local_only(parser.parse_args(["--local-only"]), []) == 0

    @pytest.mark.feature("conditions-local-only-detected")
    def test_an_empty_report_returns_zero(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert conditions_cli.report([]) == 0
        assert capsys.readouterr().out.startswith("No local only conditions")


def _clone_push(remote: Path, work: Path, name: str, body: str) -> None:
    _git(remote.parent, "clone", "-q", "-b", "dev", str(remote), str(work))
    (work / ".claude" / "conditions" / name).write_text(body)
    _commit(work, "remote change")
    _git(work, "push", "-q", "origin", "dev")


class TestGitReasonEdges:
    @pytest.mark.feature("conditions-local-only-detected")
    def test_origin_head_names_a_default_branch_outside_the_fallbacks(self, home: Path) -> None:
        remote = home / "trunk.git"
        _git(home, "init", "-q", "--bare", str(remote))
        root = home / "trunk"
        root.mkdir()
        _git(root, "init", "-q", "-b", "trunk")
        _git(root, "remote", "add", "origin", str(remote))
        path = _write(root / ".claude" / "conditions", "pre-bash-trunk.sh")
        _commit(root, "seed")
        _git(root, "push", "-q", "origin", "trunk")
        _git(root, "remote", "set-head", "origin", "trunk")
        assert conditions._remote_default(root) == "origin/trunk"
        assert conditions._git_reason(path) == ""

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_checkout_behind_origin_on_the_condition_is_listed(self, pushed_bundle: Path) -> None:
        _clone_push(pushed_bundle.parent / "remote.git", pushed_bundle.parent / "other", "pre-bash-pushed.sh", "x\n")
        _git(pushed_bundle, "fetch", "-q", "origin")
        path = pushed_bundle / ".claude" / "conditions" / "pre-bash-pushed.sh"
        assert conditions._git_reason(path) == "not pushed to the default branch"

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_file_name_that_looks_like_an_option_is_read_as_a_path(self, pushed_bundle: Path) -> None:
        path = _write(pushed_bundle / ".claude" / "conditions", "--pre-bash-dash.sh")
        _commit(pushed_bundle, "dash")
        _git(pushed_bundle, "push", "-q", "origin", "dev")
        assert conditions._git_reason(path) == ""
        path.write_text(CONDITION + "true\n")
        assert conditions._git_reason(path) == "uncommitted changes"
        _commit(pushed_bundle, "change")
        path.write_text(CONDITION)
        _commit(pushed_bundle, "restore")
        assert conditions._git_reason(path) == "not pushed to the default branch"

    @pytest.mark.feature("conditions-local-only-detected")
    def test_an_unknown_layer_is_named_by_its_source(self, home: Path) -> None:
        assert conditions._layer_reason("elsewhere", home / "pre-bash-x.sh") == "elsewhere"

    @pytest.mark.feature("conditions-local-only-detected")
    def test_no_root_bundle_means_no_root_repo(self, home: Path) -> None:
        _state(None)
        assert conditions._root_bundle_repo() == ""

    @pytest.mark.feature("conditions-local-only-detected")
    def test_built_in_entries_are_skipped_and_later_entries_still_listed(self, pushed_bundle: Path) -> None:
        built_in = profile_chain.BUILT_IN_PROFILES / "default" / ".claude" / "conditions" / "pre-bash-b.sh"
        linked = pushed_bundle.parent / "linked" / "beta" / ".claude" / "conditions" / "pre-bash-l.sh"
        found = {
            "conditions": [
                {"path": str(built_in), "source": "profile:default"},
                {"path": str(linked), "source": "profile:beta"},
            ]
        }
        assert conditions.local_only(found) == [
            {"path": str(linked), "source": "profile:beta", "reason": "linked profile"}
        ]

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_dash_named_condition_behind_origin_is_listed(self, pushed_bundle: Path) -> None:
        path = _write(pushed_bundle / ".claude" / "conditions", "--pre-bash-behind.sh")
        _commit(pushed_bundle, "dash")
        _git(pushed_bundle, "push", "-q", "origin", "dev")
        _clone_push(pushed_bundle.parent / "remote.git", pushed_bundle.parent / "other", path.name, "x\n")
        _git(pushed_bundle, "fetch", "-q", "origin")
        assert conditions._git_reason(path) == "not pushed to the default branch"

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_checkout_without_origin_has_an_empty_default(self, home: Path) -> None:
        repo = home / "lone"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "dev")
        assert conditions._remote_default(repo) == ""

    @pytest.mark.feature("conditions-local-only-detected")
    def test_a_profile_write_inside_the_root_bundle_is_allowed_with_a_hive(
        self, pushed_bundle: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "hive-001")
        result = _create(scope="profile")
        assert result["layer"] == "profile:alpha"


class TestCommandOptions:
    @pytest.mark.feature("conditions-local-only-detected")
    def test_the_options_keep_their_choices_defaults_and_help(self) -> None:
        parser = argparse.ArgumentParser()
        conditions_cli.add_arguments(parser)
        table = {a.dest: (a.choices, a.default, a.help) for a in parser._actions if a.dest != "help"}
        assert table == {
            "action": (["list"], "list", "Conditions action"),
            "step": (["pre", "post", "stop", "start"], None, "Only this step"),
            "tool": (None, "", "Show which conditions fire for this tool name"),
            "bash_command": (None, "", "Bash command to match with --tool Bash"),
            "local_only": (
                None,
                False,
                "List active conditions a hive never loads (outside a committed and pushed git path); exit 1 if any",
            ),
        }
