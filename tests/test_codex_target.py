"""Tests for the Codex target adapter (scripts/targets/codex_target.py)."""

import json
import shlex
import shutil
import subprocess
from pathlib import Path

import install  # binds the installer identity conftest patches; also used directly below
import pytest

from scripts.native_settings import native_settings
from scripts.targets.codex_target import CODEX_HOOK_EVENTS, CodexAdapter, codex_home
from tests.codex_status_line import ORDERED
from tests.skill_copies import copied


@pytest.fixture
def adapter(monkeypatch, tmp_path):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    return CodexAdapter()


def _codex_base() -> dict:
    return install._load_native_layer(install.PROFILES_DIR / "_base" / install._NATIVE_BASE_NAME["codex"])


class TestConfigToml:
    @pytest.mark.parametrize("existing", [None, "managed", "custom"])
    def test_init_writes_no_model_catalog(self, adapter, existing):
        from hooks import config

        catalog = config.AGENTIHOOKS_HOME / "codex_model_catalog.json"
        highwater = config.AGENTIHOOKS_HOME / "codex_context_highwater.json"
        config.AGENTIHOOKS_HOME.mkdir(parents=True, exist_ok=True)
        catalog.write_text(json.dumps({"models": [{"slug": "example", "max_context_window": 872000}]}))
        highwater.write_text(json.dumps({"example": 872000}))
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        config_toml = home / "config.toml"
        value = str(catalog) if existing == "managed" else str(home / "custom.json")
        if existing:
            config_toml.write_text(f'model_catalog_json = "{value}"\n')

        adapter.write_settings({})
        adapter.write_settings({})

        doc = adapter._load_toml(config_toml)
        assert doc.get("model_catalog_json") == (value if existing == "custom" else None)
        assert not catalog.exists()
        assert not highwater.exists()

    def test_list_value_is_managed_and_withdrawn(self, adapter):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        adapter.write_settings({"project_doc_fallback_filenames": ["CLAUDE.md"]})
        text = (home / "config.toml").read_text()
        assert 'project_doc_fallback_filenames = ["CLAUDE.md"]' in text
        assert text.count("CLAUDE.md") == 1
        assert json.loads((home / ".agentihooks-managed.json").read_text()) == {
            "project_doc_fallback_filenames": ["CLAUDE.md"]
        }
        adapter.teardown()
        assert "project_doc_fallback_filenames" not in (home / "config.toml").read_text()

    def test_hand_edited_list_is_left_alone(self, adapter):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        adapter.write_settings({"project_doc_fallback_filenames": ["CLAUDE.md"]})
        config = home / "config.toml"
        config.write_text(
            config.read_text().replace(
                'project_doc_fallback_filenames = ["CLAUDE.md"]',
                'project_doc_fallback_filenames = ["AGENTS.local.md"]',
                1,
            )
        )
        adapter.write_settings({"project_doc_fallback_filenames": ["CLAUDE.md"]})
        assert 'project_doc_fallback_filenames = ["AGENTS.local.md"]' in config.read_text()

    def test_hand_edits_outside_managed_keys_survive(self, adapter):
        """The highest-value invariant: re-init must never eat operator config."""
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text(
            '# operator comment\nmodel = "gpt-5.6"\n\n[model_providers.litellm]\nname = "Gateway"\n'
        )
        adapter.write_settings({"features": {"hooks": True}})
        text = (home / "config.toml").read_text()
        assert "# operator comment" in text
        assert 'model = "gpt-5.6"' in text
        assert 'name = "Gateway"' in text
        assert "hooks = true" in text

    def test_native_posture_written(self, adapter):
        """Codex posture is authored natively now, not inferred from a Claude key."""
        adapter.write_settings({"approval_policy": "never", "sandbox_mode": "danger-full-access"})
        text = (codex_home() / "config.toml").read_text()
        assert 'approval_policy = "never"' in text
        assert 'sandbox_mode = "danger-full-access"' in text

    @pytest.mark.parametrize("recorded", [None, "older"])
    def test_matching_posture_is_recorded_without_warning(self, adapter, capsys, recorded):
        import tomlkit

        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        settings = {"approval_policy": "never", "sandbox_mode": "danger-full-access"}
        (home / "config.toml").write_text(tomlkit.dumps(settings))
        if recorded:
            (home / ".agentihooks-managed.json").write_text(
                json.dumps({"approval_policy": "on-request", "sandbox_mode": "workspace-write"})
            )

        adapter.write_settings(settings)

        assert "hand-set" not in capsys.readouterr().out
        assert json.loads((home / ".agentihooks-managed.json").read_text()) == settings
        doc = tomlkit.parse((home / "config.toml").read_text())
        assert {key: doc[key] for key in settings} == settings

    def test_different_unrecorded_posture_warns_and_survives(self, adapter, said):
        import tomlkit

        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        settings = {"approval_policy": "on-request", "sandbox_mode": "workspace-write"}
        (home / "config.toml").write_text(tomlkit.dumps(settings))

        adapter.write_settings({"approval_policy": "never", "sandbox_mode": "danger-full-access"})

        warnings = [line for line in said if "hand-set" in line]
        assert warnings == [
            "  [!!] config.toml 'approval_policy' hand-set to 'on-request' (managed value would be "
            "'never') — leaving operator value in place",
            "  [!!] config.toml 'sandbox_mode' hand-set to 'workspace-write' (managed value would be "
            "'danger-full-access') — leaving operator value in place",
        ]
        doc = tomlkit.parse((home / "config.toml").read_text())
        assert {key: doc[key] for key in settings} == settings
        assert json.loads((home / ".agentihooks-managed.json").read_text()) == {}

    def test_default_translation_does_not_override_operator_choice(self, adapter):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text('approval_policy = "untrusted"\n')
        adapter.write_settings({})
        assert 'approval_policy = "untrusted"' in (home / "config.toml").read_text()

    def test_posture_change_restores_managed_values(self, adapter):
        """A profile switching posture must downgrade, not stick forever."""
        adapter.write_settings({"approval_policy": "never", "sandbox_mode": "danger-full-access"})
        text = (codex_home() / "config.toml").read_text()
        assert 'approval_policy = "never"' in text
        adapter.write_settings({"approval_policy": "on-request", "sandbox_mode": "workspace-write"})
        text = (codex_home() / "config.toml").read_text()
        assert 'approval_policy = "on-request"' in text
        assert 'sandbox_mode = "workspace-write"' in text

    def test_operator_hand_set_approval_policy_survives_reinit(self, adapter, capsys):
        adapter.write_settings({"approval_policy": "on-request", "sandbox_mode": "workspace-write"})
        home = codex_home()
        # Operator hand-edits the live key only — not our sidecar record.
        text = (
            (home / "config.toml")
            .read_text()
            .replace('approval_policy = "on-request"', 'approval_policy = "untrusted"', 1)
        )
        (home / "config.toml").write_text(text)
        adapter.write_settings({"approval_policy": "never", "sandbox_mode": "danger-full-access"})
        text = (home / "config.toml").read_text()
        assert 'approval_policy = "untrusted"' in text
        assert "hand-set" in capsys.readouterr().out

    def test_config_carries_no_table_codex_ignores(self, adapter):
        adapter.write_settings({"approval_policy": "never", "tui": {"status_line": ["model"]}})
        home = codex_home()
        assert "agentihooks" not in adapter._load_toml(home / "config.toml")
        record = {"approval_policy": "never", "tui": {"status_line": ["model"]}}
        assert (home / ".agentihooks-managed.json").read_text() == json.dumps(record, indent=2) + "\n"

    def test_unreadable_sidecar_falls_back_to_the_legacy_table(self, adapter, capsys):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text(
            'approval_policy = "untrusted"\n\n[agentihooks.managed]\napproval_policy = "on-request"\n'
        )
        (home / ".agentihooks-managed.json").write_text("{not json")
        adapter.write_settings({"approval_policy": "never"})
        assert adapter._load_toml(home / "config.toml")["approval_policy"] == "untrusted"
        assert "hand-set" in capsys.readouterr().out

    def test_legacy_managed_table_moves_to_the_sidecar(self, adapter, capsys):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text(
            'approval_policy = "untrusted"\n\n[agentihooks.managed]\napproval_policy = "on-request"\n'
        )
        adapter.write_settings({"approval_policy": "never"})
        doc = adapter._load_toml(home / "config.toml")
        assert "agentihooks" not in doc
        assert doc["approval_policy"] == "untrusted"
        assert "hand-set" in capsys.readouterr().out
        assert json.loads((home / ".agentihooks-managed.json").read_text()) == {"approval_policy": "on-request"}

    @pytest.mark.feature("codex-status-line-mandatory")
    @pytest.mark.parametrize("names", [(), ("default",), ("default", "package/roles/engineer")])
    def test_install_writes_the_ordered_status_line(self, adapter: CodexAdapter, names: tuple[str, ...]) -> None:
        chain = [(name, install.PROFILES_DIR / name) for name in names]
        adapter.write_settings(native_settings("codex", chain, None, say=lambda _line: None))
        assert adapter._load_toml(codex_home() / "config.toml")["tui"]["status_line"] == ORDERED

    @pytest.mark.parametrize("reinstall", [False, True])
    def test_installed_config_suppresses_quota_model_switch_prompt(self, adapter, reinstall):
        if reinstall:
            adapter.write_settings({"notice": {"hide_rate_limit_model_nudge": False}})
        adapter.write_settings({"model": "gpt-6.1-sol"})
        adapter.write_settings(_codex_base())
        config = adapter._load_toml(codex_home() / "config.toml")
        prompt = (Path(__file__).parent / "fixtures" / "codex_rate_limit_switch_prompt.snap").read_text()
        assert config.get("notice", {}).get("hide_rate_limit_model_nudge") is True, prompt
        assert config["model"] == "gpt-6.1-sol"

    @pytest.mark.feature("codex-status-line-mandatory")
    @pytest.mark.parametrize("recorded", [False, True])
    def test_install_replaces_another_status_line_and_says_so(
        self, adapter: CodexAdapter, said: list[str], recorded: bool
    ) -> None:
        config = codex_home() / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        if recorded:
            adapter.write_settings(_codex_base())
        his = {"status_line_use_colors": True, "theme": "his", "status_line": list(reversed(ORDERED))}
        adapter._dump_toml(config, {"approval_policy": "untrusted", "tui": his})
        said.clear()
        adapter.write_settings({**_codex_base(), "approval_policy": "never"})
        doc = adapter._load_toml(config)
        assert doc["tui"] == {**his, "status_line": ORDERED}
        assert doc["approval_policy"] == "untrusted"
        assert [line for line in said if "tui.status_line" in line] == [
            "  [!!] config.toml 'tui.status_line' held another list: replaced, this list is mandatory"
        ]
        record = json.loads((codex_home() / ".agentihooks-managed.json").read_text())
        assert record["tui"]["status_line"] == ORDERED

    @pytest.mark.feature("codex-status-line-mandatory")
    def test_a_right_status_line_is_written_in_silence(self, adapter: CodexAdapter, said: list[str]) -> None:
        for _ in range(2):
            adapter.write_settings(_codex_base())
        assert not [line for line in said if "tui.status_line" in line]
        assert adapter._load_toml(codex_home() / "config.toml")["tui"]["status_line"] == ORDERED


class TestNotify:
    SHIM = ["-m", "hooks.targets.notify_shim"]

    def _written_over(self, adapter: CodexAdapter, before: list[str]) -> list[str]:
        config = codex_home() / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(f"notify = {json.dumps(before)}\n")
        adapter.write_settings({})
        return list(adapter._load_toml(config)["notify"])

    @pytest.mark.feature("codex-notify-names-the-python-in-use")
    def test_a_notice_of_an_older_install_names_the_python_in_use(
        self, adapter: CodexAdapter, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(install, "_detect_venv", lambda: Path("/now/bin/python"))
        assert self._written_over(adapter, ["/removed/bin/python", *self.SHIM]) == ["/now/bin/python", *self.SHIM]

    @pytest.mark.feature("codex-notify-names-the-python-in-use")
    @pytest.mark.parametrize(
        "his",
        [
            ["his-notice", "turn-ended"],
            ["his-notice", "--then", '["python", "-m", "hooks.targets.notify_shim"]'],
            ["his-notice", "python", *SHIM],
        ],
    )
    def test_a_notice_of_the_operator_stays(self, adapter: CodexAdapter, his: list[str]) -> None:
        assert self._written_over(adapter, his) == his


class TestHooksJson:
    def test_context_spilling_is_disabled_on_every_handler(self, adapter):
        """Unset, codex spills any additionalContext over ~2500 tokens to disk and
        shows the model a preview — the project-context injection would never land."""
        adapter.write_settings({})
        data = json.loads((codex_home() / "hooks.json").read_text())
        for event, groups in data["hooks"].items():
            for group in groups:
                for hook in group["hooks"]:
                    if event in ("Stop", "SubagentStop", "SessionEnd", "PreCompact", "PermissionRequest"):
                        assert "additionalContextLimit" not in hook
                    else:
                        assert hook["additionalContextLimit"] == 0

    def test_all_events_wired_to_wrapper(self, adapter: CodexAdapter) -> None:
        adapter.write_settings({})
        doc = json.loads((codex_home() / "hooks.json").read_text())
        assert set(doc["hooks"].keys()) == set(CODEX_HOOK_EVENTS)
        for event, groups in doc["hooks"].items():
            command = groups[-1]["hooks"][0]["command"]
            suffix = "agentihooks-hook.sh PreToolUse" if event == "PreToolUse" else "agentihooks-hook.sh"
            assert command.endswith(suffix)
        wrapper = (codex_home() / "agentihooks-hook.sh").read_text()
        assert "AGENTIHOOKS_TARGET=codex" in wrapper

    def test_foreign_hooks_preserved(self, adapter):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        foreign = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "/usr/bin/audit-hook"}]}]}}
        (home / "hooks.json").write_text(json.dumps(foreign))
        adapter.write_settings({})
        doc = json.loads((home / "hooks.json").read_text())
        pretool_cmds = [h["command"] for g in doc["hooks"]["PreToolUse"] for h in g["hooks"]]
        assert "/usr/bin/audit-hook" in pretool_cmds
        assert any(c.endswith("agentihooks-hook.sh PreToolUse") for c in pretool_cmds)

    def test_rerun_does_not_stack_own_entries(self, adapter):
        adapter.write_settings({})
        adapter.write_settings({})
        doc = json.loads((codex_home() / "hooks.json").read_text())
        own = [
            h for g in doc["hooks"]["SessionStart"] for h in g["hooks"] if h["command"].endswith("agentihooks-hook.sh")
        ]
        assert len(own) == 1

    def test_rerun_over_unchanged_hooks_prints_no_trust_advice(self, adapter, capsys):
        adapter.write_settings({})
        before = (codex_home() / "hooks.json").stat().st_mtime_ns
        capsys.readouterr()
        adapter.write_settings({})
        adapter.post_install_reconcile([], "")
        out = capsys.readouterr().out
        assert "run /hooks" not in out
        assert "hooks.json unchanged; existing Codex hook trust holds" in out
        assert (codex_home() / "hooks.json").stat().st_mtime_ns == before

    def test_changed_hooks_file_keeps_trust_without_advice(self, adapter, capsys):
        import tomllib

        adapter.write_settings({})
        config = codex_home() / "config.toml"
        trusted = tomllib.loads(config.read_text())["hooks"]["state"]
        path = codex_home() / "hooks.json"
        doc = json.loads(path.read_text())
        del doc["hooks"]["SessionStart"]
        path.write_text(json.dumps(doc))
        capsys.readouterr()
        adapter.write_settings({})
        adapter.post_install_reconcile([], "")
        out = capsys.readouterr().out
        assert "run /hooks inside codex" not in out
        assert "Trusted" not in out
        assert "SessionStart" in json.loads(path.read_text())["hooks"]
        assert tomllib.loads(config.read_text())["hooks"]["state"] == trusted
        assert len(trusted) == len(CODEX_HOOK_EVENTS)

    def test_install_trusts_every_entry_including_foreign_groups(self, adapter):
        import tomllib

        from tests.codex_hook_fixtures import CODEX_HOOK_HASHES, CODEX_HOOKS

        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        hooks = home / "hooks.json"
        foreign = {"Interrupt": CODEX_HOOKS["hooks"]["Interrupt"], "Stop": CODEX_HOOKS["hooks"]["Stop"][1:]}
        hooks.write_text(json.dumps({"hooks": foreign}))
        (home / "config.toml").write_text(f'[hooks.state."{hooks}:interrupt:0:0"]\nenabled = false\n')

        adapter.write_settings({})

        doc = json.loads(hooks.read_text())["hooks"]
        label = {
            "SessionStart": "session_start",
            "SessionEnd": "session_end",
            "UserPromptSubmit": "user_prompt_submit",
            "PreToolUse": "pre_tool_use",
            "PostToolUse": "post_tool_use",
            "Stop": "stop",
            "SubagentStart": "subagent_start",
            "SubagentStop": "subagent_stop",
            "PreCompact": "pre_compact",
            "PermissionRequest": "permission_request",
            "Interrupt": "interrupt",
        }
        entries = {
            f"{hooks}:{label[event]}:{g}:{h}"
            for event, groups in doc.items()
            for g, group in enumerate(groups)
            for h, _ in enumerate(group["hooks"])
        }
        state = tomllib.loads((home / "config.toml").read_text())["hooks"]["state"]
        assert set(state) == entries
        assert state[f"{hooks}:interrupt:0:0"] == {"enabled": False, "trusted_hash": CODEX_HOOK_HASHES["interrupt:0:0"]}
        assert state[f"{hooks}:interrupt:1:0"] == {"trusted_hash": CODEX_HOOK_HASHES["interrupt:1:0"]}
        assert state[f"{hooks}:stop:1:0"] == {"trusted_hash": CODEX_HOOK_HASHES["stop:1:0"]}

    def test_reinstall_over_trusted_hooks_leaves_config_untouched(self, adapter, capsys):
        adapter.write_settings({})
        config = codex_home() / "config.toml"
        assert f"[OK] Trusted {len(CODEX_HOOK_EVENTS)} Codex hook entries in {config}" in capsys.readouterr().out
        text = config.read_text()
        adapter.write_settings({})
        assert "Trusted" not in capsys.readouterr().out
        assert config.read_text() == text

    @pytest.mark.parametrize("ours_first", [True, False])
    def test_reinstall_keeps_own_group_first_so_codex_trust_positions_hold(self, adapter, ours_first):
        """Codex keys hook trust by `hooks.json:<event>:<group>:<hook>`; moving a group voids its approval."""
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        ours = {"hooks": [{"type": "command", "command": str(home / "agentihooks-hook.sh")}]}
        herdr = {"hooks": [{"type": "command", "command": "bash herdr-agent-state.sh session", "timeout": 10}]}
        groups = [ours, herdr] if ours_first else [herdr, ours]
        (home / "hooks.json").write_text(json.dumps({"hooks": {"SessionStart": groups}}))
        adapter.write_settings({})
        commands = [
            g["hooks"][0]["command"] for g in json.loads((home / "hooks.json").read_text())["hooks"]["SessionStart"]
        ]
        assert commands == [str(home / "agentihooks-hook.sh"), "bash herdr-agent-state.sh session"]

    def test_disabled_foreign_hook_with_wrapper_suffix_preserved(self, adapter):
        """A substring match would misclassify `<wrapper>.disabled-by-operator` as ours."""
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        wrapper_path = home / "agentihooks-hook.sh"
        disabled_cmd = str(wrapper_path) + ".disabled-by-operator"
        foreign = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": disabled_cmd}]}]}}
        (home / "hooks.json").write_text(json.dumps(foreign))
        adapter.write_settings({})
        doc = json.loads((home / "hooks.json").read_text())
        pretool_cmds = [h["command"] for g in doc["hooks"]["PreToolUse"] for h in g["hooks"]]
        assert disabled_cmd in pretool_cmds
        assert f"{wrapper_path} PreToolUse" in pretool_cmds

    def test_stale_own_entry_under_unwired_event_reaped(self, adapter):
        """Our wrapper under an event we no longer wire (e.g. PostCompact from an
        earlier install) is reaped; a foreign group under that event survives."""
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        wrapper_cmd = str(home / "agentihooks-hook.sh")
        stale = {
            "hooks": {
                "PostCompact": [
                    {"hooks": [{"type": "command", "command": wrapper_cmd}]},
                    {"hooks": [{"type": "command", "command": "/usr/local/bin/operator-hook"}]},
                ]
            }
        }
        (home / "hooks.json").write_text(json.dumps(stale))
        adapter.write_settings({})
        doc = json.loads((home / "hooks.json").read_text())
        postcompact_cmds = [h["command"] for g in doc["hooks"].get("PostCompact", []) for h in g["hooks"]]
        assert wrapper_cmd not in postcompact_cmds
        assert "/usr/local/bin/operator-hook" in postcompact_cmds

    def test_stale_own_only_event_removed_entirely(self, adapter):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        wrapper_cmd = str(home / "agentihooks-hook.sh")
        stale = {"hooks": {"PostCompact": [{"hooks": [{"type": "command", "command": wrapper_cmd}]}]}}
        (home / "hooks.json").write_text(json.dumps(stale))
        adapter.write_settings({})
        doc = json.loads((home / "hooks.json").read_text())
        assert "PostCompact" not in doc["hooks"]

    def test_wrapper_script_quotes_paths_with_spaces(self, adapter, monkeypatch):
        spaced_root = codex_home().parent / "agenti hooks root"
        monkeypatch.setattr(install, "AGENTIHOOKS_ROOT", spaced_root)
        adapter.write_settings({})
        script = (codex_home() / "agentihooks-hook.sh").read_text()
        assert f"cd {shlex.quote(str(spaced_root))}" in script
        result = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr

    def test_config_toml_and_hooks_json_writes_leave_no_temp_files(self, adapter):
        adapter.write_settings({})
        home = codex_home()
        assert list(home.glob(".config.toml.tmp-*")) == []
        assert list(home.glob(".hooks.json.tmp-*")) == []
        assert (home / "config.toml").exists()
        assert (home / "hooks.json").exists()


class TestSharedSkillsDir:
    def test_codex_reaps_a_copilot_translated_command_shadowing_a_real_skill(self, adapter, tmp_path):
        """~/.agents/skills is shared: codex must clear copilot's translated
        command when a real skill claims that name, or the skill never lands."""
        from scripts.targets._common import TRANSLATED_COMMANDS_MANIFEST, agents_skills_home
        from scripts.targets.copilot_target import CopilotAdapter

        cmds = tmp_path / "commands"
        cmds.mkdir()
        (cmds / "shared-name.md").write_text("---\ndescription: cmd\n---\n\nold command\n")
        CopilotAdapter().install_features("commands", [("bundle", cmds)], lambda p: p.suffix == ".md")
        shared = agents_skills_home() / "shared-name"
        assert shared.is_dir() and not shared.is_symlink()
        assert TRANSLATED_COMMANDS_MANIFEST in [f.name for f in agents_skills_home().iterdir()]

        skills_src = tmp_path / "skills"
        (skills_src / "shared-name").mkdir(parents=True)
        (skills_src / "shared-name" / "SKILL.md").write_text("REAL SKILL")
        adapter.install_features("skills", [("bundle", skills_src)], lambda p: p.is_dir())

        assert copied(shared, skills_src / "shared-name")
        assert (shared / "SKILL.md").read_text() == "REAL SKILL"


class TestOwnCodexHomeSkills:
    """A CODEX_HOME of its own keeps its skills, so another Codex on the machine never sees them."""

    def test_layer_skills_go_into_the_codex_home(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from scripts.targets._common import agents_skills_home

        home = tmp_path / "own-codex"
        monkeypatch.setenv("CODEX_HOME", str(home))
        layer = tmp_path / "layer"
        (layer / "helper").mkdir(parents=True)
        (layer / "helper" / "SKILL.md").write_text("---\nname: helper\ndescription: Helps.\n---\n")
        CodexAdapter().install_features("skills", [("skill", layer)], lambda p: (p / "SKILL.md").is_file())
        assert (home / "skills" / "helper" / "SKILL.md").is_file()
        assert not (agents_skills_home() / "helper").exists()

    def test_hand_placed_skills_and_commands_go_into_the_codex_home(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from scripts.targets._common import agents_skills_home

        home = tmp_path / "own-codex"
        monkeypatch.setenv("CODEX_HOME", str(home))
        skill = install.CLAUDE_HOME / "skills" / "proxy-analyst"
        _hand_placed(skill / "SKILL.md", "---\nname: proxy-analyst\ndescription: Reads the proxy.\n---\n")
        text = "---\ndescription: Deploys the agent.\n---\n\nRun the deploy.\n"
        _hand_placed(install.CLAUDE_HOME / "commands" / "deploy-agent.md", text)
        CodexAdapter().install_features("skills", [("skill", tmp_path / "none")], lambda p: (p / "SKILL.md").is_file())
        CodexAdapter().install_features("commands", [("command", tmp_path / "none")], _is_md)
        assert copied(home / "skills" / "proxy-analyst", skill)
        assert (home / "skills" / "deploy-agent" / "SKILL.md").read_text() == text
        assert not (agents_skills_home() / "proxy-analyst").exists()
        assert not (agents_skills_home() / "deploy-agent").exists()


def _is_md(path: Path) -> bool:
    return path.suffix == ".md"


def _agent(path: Path, description: str = "Scouts.", body: str = "Read only.") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {path.stem}\ndescription: {description}\n---\n\n{body}\n")
    return path


class TestCustomAgents:
    def test_agents_are_written_as_codex_custom_agents(self, adapter, tmp_path):
        import tomllib

        _agent(tmp_path / "agents" / "scout.md")
        adapter.install_features("agents", [("agent", tmp_path / "agents")], _is_md)
        doc = tomllib.loads((codex_home() / "agents" / "scout.toml").read_text())
        assert doc == {"name": "scout", "description": "Scouts.", "developer_instructions": "Read only."}

    def test_a_later_install_removes_the_agents_it_no_longer_ships(self, adapter, tmp_path):
        src = tmp_path / "agents"
        _agent(src / "keep.md")
        dropped = _agent(src / "drop.md")
        adapter.install_features("agents", [("agent", src)], _is_md)
        dropped.unlink()
        CodexAdapter().install_features("agents", [("agent", src)], _is_md)
        assert sorted(p.name for p in (codex_home() / "agents").glob("*.toml")) == ["keep.toml"]

    def test_an_operator_agent_file_of_the_same_name_wins(self, adapter, tmp_path):
        own = codex_home() / "agents" / "scout.toml"
        own.parent.mkdir(parents=True)
        own.write_text('name = "mine"\n')
        _agent(tmp_path / "agents" / "scout.md")
        adapter.install_features("agents", [("agent", tmp_path / "agents")], _is_md)
        assert own.read_text() == 'name = "mine"\n'

    def test_agents_land_in_a_codex_home_that_does_not_exist_yet_with_their_manifest(self, adapter, tmp_path):
        import shutil

        shutil.rmtree(codex_home(), ignore_errors=True)
        _agent(tmp_path / "agents" / "scout.md")
        adapter.install_features("agents", [("agent", tmp_path / "agents")], _is_md)
        manifest = codex_home() / "agents" / ".agentihooks-manifest.json"
        assert json.loads(manifest.read_text()) == ["scout.toml"]

    def test_an_operator_agent_file_leaves_the_agents_after_it_installed(self, adapter, tmp_path):
        own = codex_home() / "agents" / "a-scout.toml"
        own.parent.mkdir(parents=True)
        own.write_text('name = "mine"\n')
        _agent(tmp_path / "agents" / "a-scout.md")
        _agent(tmp_path / "agents" / "b-helper.md")
        adapter.install_features("agents", [("agent", tmp_path / "agents")], _is_md)
        assert (codex_home() / "agents" / "b-helper.toml").is_file()

    def test_an_unreadable_agent_leaves_the_agents_after_it_installed(self, adapter, tmp_path):
        src = tmp_path / "agents"
        src.mkdir()
        (src / "a-broken.md").symlink_to(tmp_path / "missing.md")
        _agent(src / "b-helper.md")
        adapter.install_features("agents", [("agent", src)], _is_md)
        assert sorted(p.name for p in (codex_home() / "agents").glob("*.toml")) == ["b-helper.toml"]

    def test_a_managed_agent_the_operator_already_deleted_is_dropped_from_the_manifest(self, adapter, tmp_path):
        src = tmp_path / "agents"
        _agent(src / "keep.md")
        dropped = _agent(src / "drop.md")
        adapter.install_features("agents", [("agent", src)], _is_md)
        dropped.unlink()
        (codex_home() / "agents" / "drop.toml").unlink()
        CodexAdapter().install_features("agents", [("agent", src)], _is_md)
        manifest = codex_home() / "agents" / ".agentihooks-manifest.json"
        assert json.loads(manifest.read_text()) == ["keep.toml"]


class TestHandPlacedClaudeFiles:
    def test_a_hand_placed_rule_reaches_agents_md(self, adapter, tmp_path):
        _hand_placed(install.CLAUDE_HOME / "rules" / "mine.md", "Tests run in CI only.")
        adapter.install_features("rules", [("rule", tmp_path / "none")], _is_md)
        assert "<!-- rule: mine.md (local) -->\nTests run in CI only." in _agents_md(adapter, tmp_path)

    def test_a_rule_the_installer_copied_into_claude_appears_once(self, adapter, tmp_path):
        layer = tmp_path / "rules"
        layer.mkdir()
        (layer / "shipped.md").write_text("Shipped rule body.")
        copy = _hand_placed(install.CLAUDE_HOME / "rules" / "shipped.md", "Shipped rule body.")
        install._state_record_links([(copy, layer / "shipped.md", "rules")])
        adapter.install_features("rules", [("rule", layer)], _is_md)
        assert _agents_md(adapter, tmp_path).count("Shipped rule body.") == 1

    def test_a_hand_placed_skill_reaches_the_codex_skills_dir(self, adapter, tmp_path):
        from scripts.targets._common import agents_skills_home

        skill = install.CLAUDE_HOME / "skills" / "proxy-analyst"
        _hand_placed(skill / "SKILL.md", "---\nname: proxy-analyst\ndescription: Reads the proxy.\n---\n")
        adapter.install_features("skills", [("skill", tmp_path / "none")], lambda p: (p / "SKILL.md").is_file())
        assert copied(agents_skills_home() / "proxy-analyst", skill)
        shutil.rmtree(skill)
        adapter.install_features("skills", [("skill", tmp_path / "none")], lambda p: (p / "SKILL.md").is_file())
        assert not (agents_skills_home() / "proxy-analyst").exists()

    def test_a_hand_placed_command_becomes_a_codex_skill(self, adapter, tmp_path):
        from scripts.targets._common import agents_skills_home

        text = "---\ndescription: Deploys the agent.\n---\n\nRun the deploy.\n"
        _hand_placed(install.CLAUDE_HOME / "commands" / "deploy-agent.md", text)
        adapter.install_features("commands", [("command", tmp_path / "none")], _is_md)
        assert (agents_skills_home() / "deploy-agent" / "SKILL.md").read_text() == text

    def test_a_hand_placed_agent_becomes_a_codex_custom_agent(self, adapter, tmp_path):
        _agent(install.CLAUDE_HOME / "agents" / "helper.md")
        adapter.install_features("agents", [("agent", tmp_path / "none")], _is_md)
        assert (codex_home() / "agents" / "helper.toml").is_file()

    def test_a_hand_placed_skill_is_copied_by_name_and_managed_entries_are_not(self, adapter, tmp_path, capsys):
        from scripts.targets._common import agents_skills_home

        bundle = tmp_path / "bundle-skill"
        _hand_placed(bundle / "SKILL.md", "---\nname: bundle-skill\ndescription: Ships.\n---\n")
        managed = install.CLAUDE_HOME / "skills" / "bundle-skill"
        managed.parent.mkdir(parents=True, exist_ok=True)
        managed.symlink_to(bundle)
        install._state_record_links([(managed, bundle, "skills")])
        _hand_placed(install.CLAUDE_HOME / "skills" / "mine" / "SKILL.md", "---\nname: mine\ndescription: Mine.\n---\n")
        adapter.install_features("skills", [("skill", tmp_path / "none")], lambda p: (p / "SKILL.md").is_file())
        assert sorted(p.name for p in agents_skills_home().iterdir()) == ["mine"]
        assert "1 skill folder(s) written" in capsys.readouterr().out

    def test_a_hand_placed_command_never_replaces_an_operator_skill(self, adapter, tmp_path):
        from scripts.targets._common import agents_skills_home

        own = _hand_placed(agents_skills_home() / "deploy-agent" / "SKILL.md", "operator skill")
        _hand_placed(install.CLAUDE_HOME / "commands" / "deploy-agent.md", "---\ndescription: D.\n---\n\nbody\n")
        adapter.install_features("commands", [("command", tmp_path / "none")], _is_md)
        assert own.read_text() == "operator skill"

    def test_a_command_without_frontmatter_is_skipped_and_the_next_one_still_lands(self, adapter, tmp_path):
        import shutil

        from scripts.targets._common import agents_skills_home

        shutil.rmtree(agents_skills_home().parent, ignore_errors=True)
        _hand_placed(install.CLAUDE_HOME / "commands" / "a-plain.md", "no frontmatter\n")
        _hand_placed(install.CLAUDE_HOME / "commands" / "b-real.md", "---\ndescription: B.\n---\n\nbody\n")
        adapter.install_features("commands", [("command", tmp_path / "none")], _is_md)
        assert not (agents_skills_home() / "a-plain").exists()
        assert (agents_skills_home() / "b-real" / "SKILL.md").is_file()

    def test_a_hand_placed_command_removed_later_leaves_no_skill_behind(self, adapter, tmp_path):
        from scripts.targets._common import agents_skills_home

        command = _hand_placed(install.CLAUDE_HOME / "commands" / "gone.md", "---\ndescription: G.\n---\n\nbody\n")
        adapter.install_features("commands", [("command", tmp_path / "none")], _is_md)
        command.unlink()
        CodexAdapter().install_features("commands", [("command", tmp_path / "none")], _is_md)
        assert not (agents_skills_home() / "gone").exists()
        manifest = agents_skills_home() / ".agentihooks-codex-local-commands.json"
        assert json.loads(manifest.read_text()) == []

    def test_a_hand_placed_command_survives_a_second_install(self, adapter, tmp_path):
        from scripts.targets._common import agents_skills_home

        text = "---\ndescription: Deploys the agent.\n---\n\nRun the deploy.\n"
        _hand_placed(install.CLAUDE_HOME / "commands" / "deploy-agent.md", text)
        adapter.install_features("commands", [("command", tmp_path / "none")], _is_md)
        CodexAdapter().install_features("commands", [("command", tmp_path / "none")], _is_md)
        assert (agents_skills_home() / "deploy-agent" / "SKILL.md").read_text() == text

    def test_an_unreadable_hand_placed_command_leaves_the_next_one_to_land(self, adapter, tmp_path):
        from scripts.targets._common import agents_skills_home

        commands = install.CLAUDE_HOME / "commands"
        commands.mkdir(parents=True, exist_ok=True)
        (commands / "a-broken.md").symlink_to(tmp_path / "missing.md")
        _hand_placed(commands / "b-real.md", "---\ndescription: B.\n---\n\nbody\n")
        adapter.install_features("commands", [("command", tmp_path / "none")], _is_md)
        assert (agents_skills_home() / "b-real" / "SKILL.md").is_file()

    def test_a_removed_command_whose_skill_the_operator_replaced_or_deleted_keeps_the_install_running(
        self, adapter, tmp_path
    ):
        import shutil

        from scripts.targets._common import agents_skills_home

        body = "---\ndescription: C.\n---\n\nbody\n"
        commands = [_hand_placed(install.CLAUDE_HOME / "commands" / f"{name}.md", body) for name in ("linked", "gone")]
        adapter.install_features("commands", [("command", tmp_path / "none")], _is_md)
        for command in commands:
            command.unlink()
        own = _hand_placed(tmp_path / "own-skill" / "SKILL.md", "operator skill").parent
        shutil.rmtree(agents_skills_home() / "linked")
        (agents_skills_home() / "linked").symlink_to(own)
        shutil.rmtree(agents_skills_home() / "gone")
        CodexAdapter().install_features("commands", [("command", tmp_path / "none")], _is_md)
        assert (agents_skills_home() / "linked").is_symlink()
        assert (own / "SKILL.md").read_text() == "operator skill"

    def test_an_unreadable_hand_placed_rule_leaves_the_others_in_agents_md(self, adapter, tmp_path):
        rules = install.CLAUDE_HOME / "rules"
        rules.mkdir(parents=True, exist_ok=True)
        (rules / "a-broken.md").symlink_to(tmp_path / "missing.md")
        _hand_placed(rules / "b-mine.md", "Tests run in CI only.")
        adapter.install_features("rules", [("rule", tmp_path / "none")], _is_md)
        assert "<!-- rule: b-mine.md (local) -->\nTests run in CI only." in _agents_md(adapter, tmp_path)


class TestClaudeLocalEntries:
    def test_only_unledgered_unshipped_visible_matching_entries_count(self, adapter, tmp_path):
        from scripts.targets._common import claude_local_entries

        rules = install.CLAUDE_HOME / "rules"
        for name in ("mine.md", ".hidden.md", "notes.txt", "shipped.md", "copied.md"):
            _hand_placed(rules / name, name)
        install._state_record_links([(rules / "copied.md", tmp_path / "copied.md", "rules")])
        layer = tmp_path / "layer"
        _hand_placed(layer / "shipped.md", "layer")
        assert [p.name for p in claude_local_entries("rules", [("rule", layer)], _is_md)] == ["mine.md"]

    def test_a_missing_claude_dir_has_no_entries(self, adapter, tmp_path):
        from scripts.targets._common import claude_local_entries

        assert claude_local_entries("no-such-kind", [], _is_md) == []


def _hand_placed(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _agents_md(adapter: CodexAdapter, tmp_path: Path) -> str:
    prof = _hand_placed(tmp_path / "prof" / "CLAUDE.md", "persona").parent
    adapter.install_persona([("p", prof)], ["p"], None)
    return (codex_home() / "AGENTS.md").read_text()


class TestPersona:
    def test_agents_md_compiles_chain_rules_and_manifesto(self, adapter, tmp_path, monkeypatch):
        prof = tmp_path / "prof-anton"
        prof.mkdir()
        (prof / "CLAUDE.md").write_text("# Anton persona\n")
        rules_src = tmp_path / "rules"
        rules_src.mkdir()
        (rules_src / "01-style.md").write_text("Always be terse.")
        manifesto = tmp_path / "MANIFESTO.md"
        manifesto.write_text("# Doctrine\n")
        monkeypatch.setenv("CI_MANIFESTO_PATH", str(manifesto))

        adapter.install_features("rules", [("rule", rules_src)], lambda p: p.suffix == ".md")
        adapter.install_persona([("anton", prof)], ["anton"], None)

        text = (codex_home() / "AGENTS.md").read_text()
        assert "<!-- profile: anton -->" in text
        assert "# Anton persona" in text
        # Identity preamble pins the persona ahead of everything else, naming
        # the chain, so codex's own system-prompt identity doesn't win.
        assert "# Identity — who you are" in text
        assert "You are **anton**" in text
        assert text.index("# Identity") < text.index("<!-- profile: anton -->")
        assert "<!-- rule: 01-style.md" in text
        assert "Always be terse." in text
        assert "<!-- ci-manifesto -->" in text
        # Size ceiling landed in config.toml with margin above the payload.
        cfg = (codex_home() / "config.toml").read_text()
        assert "project_doc_max_bytes" in cfg

    def test_unmanaged_agents_md_backed_up(self, adapter, tmp_path):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "AGENTS.md").write_text("# operator's own file\n")
        prof = tmp_path / "p"
        prof.mkdir()
        (prof / "CLAUDE.md").write_text("persona")
        adapter.install_persona([("p", prof)], ["p"], None)
        backups = (
            list(home.glob("AGENTS.md.bak.*")) + list(home.glob("AGENTS.md.*.bak*")) + list(home.glob("AGENTS*.bak.*"))
        )
        assert backups, "pre-existing unmanaged AGENTS.md must be backed up"

    def test_operator_content_after_footer_survives_rerun(self, adapter, tmp_path):
        prof = tmp_path / "p"
        prof.mkdir()
        (prof / "CLAUDE.md").write_text("persona v1")
        adapter.install_persona([("p", prof)], ["p"], None)
        dst = codex_home() / "AGENTS.md"
        text = dst.read_text()
        assert "<!-- agentihooks:managed-end -->" in text

        dst.write_text(text + "\n## Operator notes\nDo not touch below this line.\n")

        (prof / "CLAUDE.md").write_text("persona v2")
        adapter.install_persona([("p", prof)], ["p"], None)
        text = dst.read_text()
        assert "persona v2" in text
        assert "persona v1" not in text
        assert "## Operator notes" in text
        assert "Do not touch below this line." in text

    def test_legacy_managed_header_without_footer_backed_up_once(self, adapter, tmp_path):
        from scripts.targets.codex_target import _MANAGED_HEADER

        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "AGENTS.md").write_text(_MANAGED_HEADER + "\nold content, predates the footer marker\n")
        prof = tmp_path / "p"
        prof.mkdir()
        (prof / "CLAUDE.md").write_text("persona")
        adapter.install_persona([("p", prof)], ["p"], None)
        backups = (
            list(home.glob("AGENTS.md.bak.*")) + list(home.glob("AGENTS.md.*.bak*")) + list(home.glob("AGENTS*.bak.*"))
        )
        assert backups, "legacy managed AGENTS.md without a footer marker must be backed up once"

    def test_codex_only_profile_persona_comes_from_dot_codex_agents_md(self, adapter, tmp_path):
        prof = tmp_path / "donna"
        (prof / ".codex").mkdir(parents=True)
        (prof / ".codex" / "AGENTS.md").write_text("# Donna persona\n")
        adapter.install_persona([("donna", prof)], ["donna"], None)
        text = (codex_home() / "AGENTS.md").read_text()
        assert "<!-- profile: donna -->" in text
        assert "# Donna persona" in text

    def test_claude_md_wins_when_a_profile_has_both(self, adapter, tmp_path):
        prof = tmp_path / "mixed"
        prof.mkdir()
        (prof / "CLAUDE.md").write_text("claude persona")
        (prof / ".codex").mkdir()
        (prof / ".codex" / "AGENTS.md").write_text("codex persona")
        adapter.install_persona([("mixed", prof)], ["mixed"], None)
        text = (codex_home() / "AGENTS.md").read_text()
        assert "codex persona" in text
        assert "claude persona" not in text


class TestPrompts:
    def _commands(self, tmp_path):
        d = tmp_path / "commands"
        d.mkdir(exist_ok=True)
        (d / "deploy.md").write_text("---\ndescription: Deploy\n---\n\nDeploy now.\n")
        return [("command", d)]

    def test_commands_write_no_prompts_folder(self, adapter, tmp_path):
        adapter.install_features("commands", self._commands(tmp_path), lambda p: p.suffix == ".md")
        assert not (codex_home() / "prompts").exists()

    def test_prompts_an_earlier_install_wrote_are_removed(self, adapter, tmp_path):
        dst_dir = codex_home() / "prompts"
        dst_dir.mkdir(parents=True)
        (dst_dir / "deploy.md").write_text("translated by an earlier install\n")
        (dst_dir / "mine.md").write_text("# operator's own prompt\n")
        (dst_dir / ".agentihooks-manifest.json").write_text('["gone.md", "deploy.md"]')
        adapter.install_features("commands", self._commands(tmp_path), lambda p: p.suffix == ".md")
        assert sorted(p.name for p in dst_dir.iterdir()) == ["mine.md"]


class TestMcp:
    def test_stdio_and_http_translate_sse_skipped(self, adapter, capsys):
        adapter.register_mcp(
            {
                "agentihooks": {"command": "/py", "args": ["-m", "hooks.mcp"]},
                "agentibrain": {"type": "sse", "url": "http://localhost:8104/sse"},
                "remote": {"type": "http", "url": "https://x.example/mcp", "headers": {"A": "B"}},
            }
        )
        text = (codex_home() / "config.toml").read_text()
        assert "[mcp_servers.agentihooks]" in text
        assert "agentibrain" not in text
        assert "[mcp_servers.remote]" in text and "http_headers" in text
        assert "SSE" in capsys.readouterr().out

    def test_bearer_placeholder_maps_to_env_var(self, adapter, capsys):
        adapter.register_mcp(
            {
                "gateway": {
                    "type": "http",
                    "url": "https://g.example/mcp",
                    "headers": {"Authorization": "Bearer ${MCP_GATEWAY_KEY}", "X-Env": "${OTHER}"},
                }
            }
        )
        text = (codex_home() / "config.toml").read_text()
        assert 'bearer_token_env_var = "MCP_GATEWAY_KEY"' in text
        assert "${MCP_GATEWAY_KEY}" not in text, "placeholder must never land literally"
        assert "${OTHER}" not in text
        assert 'X-Env = "OTHER"' in text

    def test_unbraced_bearer_maps_to_env_var(self, adapter):
        adapter.register_mcp(
            {"gw": {"type": "http", "url": "https://gw.example/mcp", "headers": {"Authorization": "Bearer $GW_TOKEN"}}}
        )
        text = (codex_home() / "config.toml").read_text()
        assert 'bearer_token_env_var = "GW_TOKEN"' in text

    def test_whole_header_reference_maps_to_env_http_headers(self, adapter, capsys):
        import tomllib

        headers = {"X-Env": "${OTHER}", "X-Tok": "$MY_TOKEN", "X-Mix": "pre-${MIX}", "X-Def": "${D:-x}"}
        adapter.register_mcp({"gw": {"type": "http", "url": "https://gw.example/mcp", "headers": headers}})
        entry = tomllib.loads((codex_home() / "config.toml").read_text())["mcp_servers"]["gw"]
        assert entry == {"url": "https://gw.example/mcp", "env_http_headers": {"X-Env": "OTHER", "X-Tok": "MY_TOKEN"}}
        printed = " ".join(capsys.readouterr().out.split())
        for header in ("X-Mix", "X-Def"):
            assert f"MCP 'gw' header '{header}' uses a ${{VAR}}/$VAR reference" in printed

    def test_tool_allowlist_and_denylist_survive(self, adapter):
        import tomllib

        tools = ["lf-swarm_traces_by_tag", "lf-swarm_session_timeline"]
        spec = {"type": "http", "url": "https://gw.example/mcp", "enabled_tools": tools, "disabled_tools": ["lf-x"]}
        adapter.register_mcp({"gw": spec})
        entry = tomllib.loads((codex_home() / "config.toml").read_text())["mcp_servers"]["gw"]
        assert entry == {"url": "https://gw.example/mcp", "enabled_tools": tools, "disabled_tools": ["lf-x"]}

    def test_entry_names_why_a_server_cannot_mount(self):
        from scripts.targets.codex_target import codex_mcp_entry

        tok = "ghp_" + "h" * 36
        assert codex_mcp_entry("s", {"type": "sse", "url": "http://x/sse"}) == (None, "codex has no SSE transport")
        assert codex_mcp_entry("n", {"type": "http"}) == (None, "no command or url")
        credentialed = codex_mcp_entry("c", {"type": "http", "url": f"https://u:{tok}@g.example/mcp"})
        assert credentialed == (None, "credential-shaped literal in url, command or args")
        assert codex_mcp_entry("ok", {"command": "/bin/a"}) == ({"command": "/bin/a"}, "")

    def test_credential_in_url_drops_the_whole_server(self, adapter, capsys):
        tok = "ghp_" + "h" * 36
        adapter.register_mcp({"bad": {"type": "http", "url": f"https://user:{tok}@gw.example/mcp"}})
        assert "bad" not in (codex_home() / "config.toml").read_text()
        assert "NOT written" in capsys.readouterr().out

    def test_registered_names_recorded_for_teardown(self, adapter):
        adapter.register_mcp({"a": {"command": "/bin/a"}})
        state = install._load_state()
        assert "a" in install._global_record(state, "codex").get("managed_mcp", [])

    @staticmethod
    def _install_run(servers: dict, persisted: str = "p") -> CodexAdapter:
        run = CodexAdapter()
        run.register_mcp(servers)
        install._register_target_global(persisted, target="codex")
        run.post_install_reconcile(["p"], persisted)
        return run

    def test_reinstall_prunes_servers_the_chain_no_longer_ships(self, adapter, capsys):
        self._install_run({name: {"command": f"/bin/{name}"} for name in ("a", "b", "c")})
        run = self._install_run({"a": {"command": "/bin/a"}})
        assert set(run._load_toml(codex_home() / "config.toml")["mcp_servers"]) == {"a"}
        assert install._global_record(install._load_state(), "codex")["managed_mcp"] == ["a"]
        assert "Removed 2 codex MCP server(s) no longer shipped: b, c" in capsys.readouterr().out

    def test_reinstall_survives_a_recorded_server_the_operator_removed(self, adapter):
        self._install_run({"a": {"command": "/bin/a"}, "b": {"command": "/bin/b"}})
        config = codex_home() / "config.toml"
        doc = adapter._load_toml(config)
        del doc["mcp_servers"]["b"]
        adapter._dump_toml(config, doc)
        self._install_run({"a": {"command": "/bin/a"}})
        assert install._global_record(install._load_state(), "codex")["managed_mcp"] == ["a"]

    def test_reinstall_keeps_operator_servers(self, adapter):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text('[mcp_servers.mine]\ncommand = "/bin/mine"\n')
        self._install_run({"a": {"command": "/bin/a"}})
        run = self._install_run({"a": {"command": "/bin/a"}})
        assert "mine" in run._load_toml(home / "config.toml")["mcp_servers"]

    def test_reinstall_keeps_servers_when_a_profile_did_not_resolve(self, adapter, capsys):
        self._install_run({"a": {"command": "/bin/a"}, "b": {"command": "/bin/b"}})
        run = self._install_run({"a": {"command": "/bin/a"}}, persisted="p,gone,lost")
        assert set(run._load_toml(codex_home() / "config.toml")["mcp_servers"]) == {"a", "b"}
        assert "profile(s) gone, lost did not resolve" in capsys.readouterr().out

    _SERVERS = {
        "atl": {"type": "http", "url": "https://mcp.example.com/v1/mcp"},
        "brain": {"type": "http", "url": "http://localhost:8104/mcp"},
        "gw": {"type": "http", "url": "https://gw.example/mcp", "headers": {"Authorization": "Bearer ${GW_KEY}"}},
        "cmd": {"command": "/bin/cmd"},
    }

    @staticmethod
    def _manual_install(manual: bool = True) -> dict:
        import tomllib

        run = CodexAdapter()
        run.write_settings({"_agentihooks": {"mcpManualSignIn": True}} if manual else {})
        run.register_mcp(TestMcp._SERVERS)
        return tomllib.loads((codex_home() / "config.toml").read_text())["mcp_servers"]

    def test_manual_sign_in_servers_start_disabled(self, adapter):
        servers = self._manual_install()
        assert servers["atl"]["enabled"] is False
        assert all("enabled" not in servers[name] for name in ("brain", "gw", "cmd"))

    def test_an_operator_enable_survives_reinstall(self, adapter):
        self._manual_install()
        config = codex_home() / "config.toml"
        config.write_text(config.read_text().replace("enabled = false", "enabled = true"))
        assert self._manual_install()["atl"]["enabled"] is True

    def test_without_the_directive_no_server_is_disabled(self, adapter):
        assert all("enabled" not in entry for entry in self._manual_install(manual=False).values())

    def test_a_layer_that_enables_a_sign_in_server_keeps_it_enabled(self, adapter):
        run = CodexAdapter()
        run.write_settings({"_agentihooks": {"mcpManualSignIn": True}})
        run.register_mcp({"atl": {**self._SERVERS["atl"], "enabled": True}})
        assert run._load_toml(codex_home() / "config.toml")["mcp_servers"]["atl"]["enabled"] is True

    def test_an_adapter_that_read_no_settings_asks_for_no_manual_sign_in(self):
        assert CodexAdapter()._manual_sign_in is False

    @pytest.mark.parametrize(
        ("entry", "manual"),
        [
            ({"url": "https://mcp.example.com/mcp"}, True),
            ({"url": "http://localhost:8104/mcp"}, False),
            ({"url": "http://127.0.0.1:9121/mcp"}, False),
            ({"url": "http://[::1]:9121/mcp"}, False),
            ({"url": "https://gw.example/mcp", "bearer_token_env_var": "K"}, False),
            ({"url": "https://gw.example/mcp", "env_http_headers": {"X": "K"}}, False),
            ({"url": "https://gw.example/mcp", "http_headers": {"X": "v"}}, False),
            ({"command": "/bin/cmd"}, False),
        ],
    )
    def test_signs_in_by_hand(self, entry, manual):
        from scripts.targets.codex_target import signs_in_by_hand

        assert signs_in_by_hand(entry) is manual

    def test_credential_shaped_header_dropped(self, adapter, capsys):
        # Built by concatenation so the literal secret-shaped string never appears
        # whole anywhere else in this file.
        dummy_key = "AKIA" + "TESTDUMMY0000000"
        adapter.register_mcp(
            {
                "gateway": {
                    "type": "http",
                    "url": "https://g.example/mcp",
                    "headers": {"X-Api-Key": dummy_key},
                }
            }
        )
        text = (codex_home() / "config.toml").read_text()
        assert dummy_key not in text
        out = capsys.readouterr().out
        assert "X-Api-Key" in out
        assert "gateway" in out

    def test_credential_concatenated_onto_a_placeholder_is_dropped(self, adapter, capsys):
        """A value merely CONTAINING ${VAR} must not skip the scan."""
        dummy_key = "AKIA" + "TESTDUMMY0000000"
        adapter.register_mcp({"local": {"command": "/py", "env": {"UPSTREAM_KEY": "${SAFE_VAR}-and-" + dummy_key}}})
        text = (codex_home() / "config.toml").read_text()
        assert dummy_key not in text
        assert "UPSTREAM_KEY" in capsys.readouterr().out

    def test_pure_env_reference_still_survives(self, adapter):
        adapter.register_mcp({"local": {"command": "/py", "env": {"UPSTREAM_KEY": "${MY_TOKEN}"}}})
        assert "${MY_TOKEN}" in (codex_home() / "config.toml").read_text()

    def test_a_plain_env_value_is_kept_with_no_shell_around_the_server(self, adapter: CodexAdapter) -> None:
        import tomllib

        adapter.register_mcp({"loc": {"command": "/py", "env": {"MODE": "prod"}}})
        entry = tomllib.loads((codex_home() / "config.toml").read_text())["mcp_servers"]["loc"]
        assert entry == {"command": "/py", "env": {"MODE": "prod"}}

    def test_env_reference_resolved_by_bash_wrapper(self, adapter: CodexAdapter) -> None:
        import tomllib

        adapter.register_mcp(
            {"pw": {"command": "npx", "args": ["server"], "env": {"TOKEN": "${SRC_TOKEN}", "WSLENV": "TOKEN"}}}
        )
        entry = tomllib.loads((codex_home() / "config.toml").read_text())["mcp_servers"]["pw"]
        assert entry["command"] == "bash"
        assert entry["args"] == ["-c", 'TOKEN="${SRC_TOKEN}" exec "$0" "$@"', "npx", "server"]
        assert entry["env_vars"] == ["SRC_TOKEN"]
        assert entry["env"] == {"WSLENV": "TOKEN"}

    def test_credential_shaped_env_var_dropped(self, adapter, capsys):
        dummy_key = "AKIA" + "TESTDUMMY0000000"
        adapter.register_mcp(
            {
                "local": {
                    "command": "/py",
                    "args": ["-m", "server"],
                    "env": {"UPSTREAM_KEY": dummy_key},
                }
            }
        )
        text = (codex_home() / "config.toml").read_text()
        assert dummy_key not in text
        out = capsys.readouterr().out
        assert "UPSTREAM_KEY" in out
        assert "local" in out

    def test_skills_symlinked_to_agents_dir(self, adapter, tmp_path):
        src = tmp_path / "skills"
        (src / "my-skill").mkdir(parents=True)
        (src / "my-skill" / "SKILL.md").write_text("---\nname: my-skill\n---\nbody")
        adapter.install_features("skills", [("skill", src)], lambda p: p.is_dir())
        from scripts.targets.codex_target import agents_skills_home

        assert (agents_skills_home() / "my-skill").exists()

    def test_native_key_reference_forwards_without_a_shell(self, adapter):
        import tomllib

        adapter.register_mcp({"loc": {"command": "/py", "env": {"GOOGLE_API_KEY": "${GOOGLE_API_KEY}"}}})
        entry = tomllib.loads((codex_home() / "config.toml").read_text())["mcp_servers"]["loc"]
        assert entry == {"command": "/py", "env_vars": ["GOOGLE_API_KEY"]}

    @pytest.mark.parametrize("host, shell", [("linux", "sh"), ("win32", "cmd.exe")])
    def test_renamed_reference_uses_a_host_shell_when_bash_is_missing(
        self, adapter: CodexAdapter, monkeypatch: pytest.MonkeyPatch, host: str, shell: str
    ) -> None:
        import sys
        import tomllib

        monkeypatch.setattr(sys, "platform", host)
        monkeypatch.setattr(shutil, "which", lambda name: None if name == "bash" else f"/usr/bin/{name}")
        adapter.register_mcp({"pw": {"command": "node", "args": ["srv.js"], "env": {"TOKEN": "${SRC_TOKEN}"}}})
        entry = tomllib.loads((codex_home() / "config.toml").read_text())["mcp_servers"]["pw"]
        assert entry["command"] == shell
        if host == "win32":
            assert entry["args"] == ["/d", "/s", "/c", 'set "TOKEN=${SRC_TOKEN}" && "node" "srv.js"']
        else:
            assert entry["args"] == ["-c", 'TOKEN="${SRC_TOKEN}" exec "$0" "$@"', "node", "srv.js"]
        assert entry["env_vars"] == ["SRC_TOKEN"]
        assert "env" not in entry


@pytest.fixture
def said(monkeypatch):
    from scripts.targets._common import _install_module

    lines: list[str] = []
    monkeypatch.setattr(_install_module(), "_cprint", lambda msg, **kwargs: lines.append(msg))
    return lines


class TestCodexEntry:
    def test_stdio_keeps_command_args_and_forwards_references(self, said):
        from scripts.targets.codex_target import codex_mcp_entry

        dummy = "AKIA" + "TESTDUMMY0000000"
        spec = {"command": "/py", "args": ["-m", "s"], "env": {"KEY": dummy, "REF": "${SRC}", "LIT": "1"}}
        assert codex_mcp_entry("loc", spec) == (
            {
                "command": "bash",
                "args": ["-c", 'REF="${SRC}" exec "$0" "$@"', "/py", "-m", "s"],
                "env": {"LIT": "1"},
                "env_vars": ["SRC"],
            },
            "",
        )
        assert said == [
            "  [!!] MCP 'loc' env var 'KEY' looks like a credential (aws_access_key) — dropped from config.toml. "
            "Export it in the shell environment instead of writing it to disk."
        ]

    def test_strict_secrets_are_dropped_and_every_finding_named(self, said):
        from scripts.targets.codex_target import codex_mcp_entry

        both = "AKIA" + "TESTDUMMY0000000 " + "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijklmnop"
        assert codex_mcp_entry("loc", {"command": "/py", "env": {"KEY": both}}) == ({"command": "/py"}, "")
        assert codex_mcp_entry("gw", {"url": "https://g.example", "headers": {"K": both}}) == (
            {"url": "https://g.example"},
            "",
        )
        assert said == [
            "  [!!] MCP 'loc' env var 'KEY' looks like a credential (aws_access_key, jwt_token) — dropped from "
            "config.toml. Export it in the shell environment instead of writing it to disk.",
            "  [!!] MCP 'gw' header 'K' looks like a credential (aws_access_key, jwt_token) — dropped from config.toml. "
            "Reference it via Authorization Bearer ${VAR} (mapped to bearer_token_env_var) instead of a literal value.",
        ]

    def test_credential_in_args_names_the_server_and_file(self, said):
        from scripts.targets.codex_target import codex_mcp_entry

        tok = "ghp_" + "h" * 36
        assert codex_mcp_entry("leak", {"command": "/a", "args": ["--t", tok]}) == (
            None,
            "credential-shaped literal in url, command or args",
        )
        assert said == [
            "  [!!] MCP 'leak' carries credential-shaped literals in args[1] (github_token) — server NOT written to "
            "config.toml. Reference secrets via environment variables instead of embedding the value."
        ]

    def test_stdio_without_args_or_env_is_only_its_command(self, said):
        from scripts.targets.codex_target import codex_mcp_entry

        assert codex_mcp_entry("a", {"command": "/a", "args": [], "env": {}}) == ({"command": "/a"}, "")
        assert said == []

    def test_http_headers_split_by_how_codex_can_send_them(self, said):
        from scripts.targets.codex_target import codex_mcp_entry

        dummy = "AKIA" + "TESTDUMMY0000000"
        headers = {
            "authorization": "Bearer ${GW}",
            "Host": "h.example",
            "X-Env": "${E}",
            "X-Bare": "$B",
            "X-Mix": "a-${M}",
            "X-Key": dummy,
        }
        entry, reason = codex_mcp_entry("gw", {"url": "https://g.example/mcp", "headers": headers})
        assert reason == ""
        assert entry == {
            "url": "https://g.example/mcp",
            "bearer_token_env_var": "GW",
            "http_headers": {"Host": "h.example"},
            "env_http_headers": {"X-Env": "E", "X-Bare": "B"},
        }
        assert said == [
            "  [!!] MCP 'gw' header 'X-Mix' uses a ${VAR}/$VAR reference inside a longer value — codex does not "
            "expand these; header dropped. Make the whole value one ${VAR} (mapped to env_http_headers) or an "
            "Authorization Bearer ${VAR} (mapped to bearer_token_env_var).",
            "  [!!] MCP 'gw' header 'X-Key' looks like a credential (aws_access_key) — dropped from config.toml. "
            "Reference it via Authorization Bearer ${VAR} (mapped to bearer_token_env_var) instead of a literal value.",
        ]

    def test_a_non_authorization_bearer_header_is_an_env_header_only_when_whole(self, said):
        from scripts.targets.codex_target import codex_mcp_entry

        entry, _ = codex_mcp_entry("gw", {"url": "https://g.example/mcp", "headers": {"X-Proxy": "Bearer ${P}"}})
        assert entry == {"url": "https://g.example/mcp"}

    def test_filters_copy_and_empty_filters_stay_out(self, said):
        from scripts.targets.codex_target import codex_mcp_entry

        spec = {"url": "https://g.example/mcp", "enabled_tools": ("a", "b"), "disabled_tools": []}
        assert codex_mcp_entry("gw", spec) == ({"url": "https://g.example/mcp", "enabled_tools": ["a", "b"]}, "")

    def test_declared_approval_mode_reaches_codex(self, said):
        from scripts.targets.codex_target import codex_mcp_entry

        spec = {"url": "https://g.example/mcp", "default_tools_approval_mode": "approve"}
        assert codex_mcp_entry("gw", spec) == (
            {"url": "https://g.example/mcp", "default_tools_approval_mode": "approve"},
            "",
        )
        assert codex_mcp_entry("gw", {**spec, "default_tools_approval_mode": ""}) == (
            {"url": "https://g.example/mcp"},
            "",
        )

    def test_unmountable_servers_say_why(self, said):
        from scripts.targets.codex_target import codex_mcp_entry

        assert codex_mcp_entry("old", {"type": "sse", "url": "http://x/sse"}) == (None, "codex has no SSE transport")
        assert codex_mcp_entry("cmd-sse", {"type": "sse", "command": "/a"}) == (None, "codex has no SSE transport")
        assert codex_mcp_entry("typed", {"type": "http", "command": "/a"}) == ({"command": "/a"}, "")
        assert codex_mcp_entry("none", {}) == (None, "no command or url")
        assert said == [
            "  [!!] MCP 'old' uses SSE — codex has no SSE transport; skipped. "
            "Expose a streamable-HTTP endpoint and re-run init.",
            "  [!!] MCP 'cmd-sse' uses SSE — codex has no SSE transport; skipped. "
            "Expose a streamable-HTTP endpoint and re-run init.",
        ]

    def test_codex_native_stdio_keys_reach_the_entry(self, said: list[str]) -> None:
        from scripts.targets.codex_target import codex_mcp_entry

        spec = {
            "command": "/py",
            "env_vars": ["TOK"],
            "cwd": "/work",
            "startup_timeout_sec": 60,
            "tool_timeout_sec": 120,
            "enabled": False,
        }
        assert codex_mcp_entry("loc", spec) == (spec, "")
        assert said == []

    def test_native_env_vars_merge_with_forwarded_references(self, said: list[str]) -> None:
        from scripts.targets.codex_target import codex_mcp_entry

        spec = {"command": "/py", "env": {"REF": "${SRC}", "DUP": "${TOK}"}, "env_vars": ["TOK", "NAT"]}
        entry, _ = codex_mcp_entry("loc", spec)
        assert entry is not None
        assert entry["env_vars"] == ["NAT", "SRC", "TOK"]

    def test_codex_native_http_forwarding_reaches_the_entry(self, said: list[str]) -> None:
        from scripts.targets.codex_target import codex_mcp_entry

        spec = {"url": "https://g.example/mcp", "bearer_token_env_var": "GW", "env_http_headers": {"X-N": "N"}}
        assert codex_mcp_entry("gw", spec) == (spec, "")

    def test_claude_shaped_headers_win_over_native_forwarding(self, said: list[str]) -> None:
        from scripts.targets.codex_target import codex_mcp_entry

        spec = {
            "url": "https://g.example/mcp",
            "headers": {"Authorization": "Bearer ${HDR}", "X-Env": "${E}"},
            "bearer_token_env_var": "NATIVE",
            "env_http_headers": {"X-Env": "OLD", "X-N": "N"},
        }
        assert codex_mcp_entry("gw", spec) == (
            {
                "url": "https://g.example/mcp",
                "bearer_token_env_var": "HDR",
                "env_http_headers": {"X-Env": "E", "X-N": "N"},
            },
            "",
        )

    def test_credential_shaped_native_values_are_dropped(self, said: list[str]) -> None:
        from scripts.targets.codex_target import codex_mcp_entry

        both = "AKIA" + "TESTDUMMY0000000 " + "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijklmnop"
        spec = {
            "url": "https://g.example/mcp",
            "bearer_token_env_var": both,
            "env_http_headers": {"X-Api": both},
            "env_vars": [both],
            "tool_timeout_sec": 30,
        }
        assert codex_mcp_entry("gw", spec) == ({"url": "https://g.example/mcp", "tool_timeout_sec": 30}, "")
        assert said == [
            f"  [!!] MCP 'gw' {key} looks like a credential (aws_access_key, jwt_token) — dropped from config.toml. "
            "Name an environment variable instead of writing its value."
            for key in ("env_vars", "env_http_headers", "bearer_token_env_var")
        ]

    @pytest.mark.parametrize("key", ["env_vars", "env_http_headers", "cwd", "enabled"])
    def test_empty_native_values_survive_and_none_stays_out(self, said: list[str], key: str) -> None:
        from scripts.targets.codex_target import codex_mcp_entry

        empty = {"env_vars": [], "env_http_headers": {}, "cwd": "", "enabled": False}[key]
        assert codex_mcp_entry("a", {"command": "/a", key: empty}) == ({"command": "/a", key: empty}, "")
        assert codex_mcp_entry("a", {"command": "/a", key: None}) == ({"command": "/a"}, "")

    def test_oauth_client_id_carried_to_the_entry(self, said: list[str]) -> None:
        from scripts.targets.codex_target import codex_mcp_entry

        spec = {"url": "https://gmail.example/mcp", "oauth": {"client_id": "abc123.apps.googleusercontent.com"}}
        assert codex_mcp_entry("google-gmail", spec) == (
            {"url": "https://gmail.example/mcp", "oauth": {"client_id": "abc123.apps.googleusercontent.com"}},
            "",
        )

    def test_claude_shaped_oauth_client_id_is_mapped(self, said: list[str]) -> None:
        from scripts.targets.codex_target import codex_mcp_entry

        spec = {"command": "/py", "oauth": {"clientId": "abc123.apps.googleusercontent.com"}}
        entry, _ = codex_mcp_entry("google-drive", spec)
        assert entry is not None
        assert entry["oauth"] == {"client_id": "abc123.apps.googleusercontent.com"}

    def test_oauth_without_a_client_id_is_dropped(self, said: list[str]) -> None:
        from scripts.targets.codex_target import codex_mcp_entry

        entry, _ = codex_mcp_entry("gw", {"command": "/py", "oauth": {}})
        assert entry is not None
        assert "oauth" not in entry


class TestPersonaIdentityNaming:
    """A linked profile is a capability layer, not part of the persona name."""

    def _profile(self, tmp_path, name):
        d = tmp_path / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "CLAUDE.md").write_text(f"# {name} persona")
        return d

    def test_linked_profile_is_a_layer_not_the_name(self, adapter, tmp_path, monkeypatch):
        monkeypatch.setattr(install, "_load_state", lambda: {"linked_profiles": [{"name": "brain"}]})
        dirs = [("anton", self._profile(tmp_path, "anton")), ("brain", self._profile(tmp_path, "brain"))]
        adapter.install_persona(dirs, ["anton", "brain"], None)
        text = (codex_home() / "AGENTS.md").read_text()
        assert "You are **anton**" in text
        assert "**anton,brain**" not in text
        assert "Layered on top: **brain**" in text

    def test_no_linked_profiles_names_the_base(self, adapter, tmp_path, monkeypatch):
        monkeypatch.setattr(install, "_load_state", lambda: {"linked_profiles": []})
        adapter.install_persona([("anton", self._profile(tmp_path, "anton"))], ["anton"], None)
        text = (codex_home() / "AGENTS.md").read_text()
        assert "You are **anton**" in text
        assert "Layered on top" not in text

    def test_preamble_defers_to_the_precedence_floors(self, adapter, tmp_path, monkeypatch):
        """Two sections each claiming 'read me first' is how a floor gets
        argued away — the identity preamble must yield to Precedence."""
        monkeypatch.setattr(install, "_load_state", lambda: {"linked_profiles": []})
        adapter.install_persona([("anton", self._profile(tmp_path, "anton"))], ["anton"], None)
        text = (codex_home() / "AGENTS.md").read_text()
        assert "It grants no precedence" in text.replace("\n", " ")
        assert "HARD FLOOR) outrank everything here" in text.replace("\n", " ")

    def test_case_mismatch_does_not_leak_a_layer_into_the_name(self, adapter, tmp_path, monkeypatch):
        """linked_profiles stores the alias as typed; a chain written with
        different casing must still treat it as a layer."""
        monkeypatch.setattr(install, "_load_state", lambda: {"linked_profiles": [{"name": "Brain"}]})
        dirs = [("anton", self._profile(tmp_path, "anton")), ("brain", self._profile(tmp_path, "brain"))]
        adapter.install_persona(dirs, ["anton", "brain"], None)
        text = (codex_home() / "AGENTS.md").read_text()
        assert "You are **anton**" in text
        assert "Layered on top: **brain**" in text

    def test_all_linked_chain_recovers_to_the_first_element(self, adapter, tmp_path, monkeypatch):
        """Inconsistent state (every chain entry also registered as linked):
        the chain is written base-first, so chain[0] is the recovery and the
        rest are still described as layers."""
        monkeypatch.setattr(install, "_load_state", lambda: {"linked_profiles": [{"name": "anton"}, {"name": "brain"}]})
        dirs = [("anton", self._profile(tmp_path, "anton")), ("brain", self._profile(tmp_path, "brain"))]
        adapter.install_persona(dirs, ["anton", "brain"], None)
        text = (codex_home() / "AGENTS.md").read_text()
        assert "You are **anton**" in text
        assert "**anton,brain**" not in text

    def test_install_module_accepts_the_main_identity(self, monkeypatch):
        """`python scripts/install.py` registers the installer as __main__."""
        import sys

        from scripts.targets import codex_target

        monkeypatch.delitem(sys.modules, "install", raising=False)
        monkeypatch.delitem(sys.modules, "scripts.install", raising=False)
        fake = type(sys)("__main__")
        fake.__file__ = "/somewhere/scripts/install.py"
        fake.MARKER = "from-main"
        monkeypatch.setitem(sys.modules, "__main__", fake)
        assert codex_target._install_module().MARKER == "from-main"


class TestHooksUtilsTransport:
    """The url form must never hardcode a scheme, and the transport must be
    resolved the same way the claude path resolves it (sonar S5332 flagged the
    hardcoded http:// here after the claude path had already fixed it)."""

    def _entry(self, monkeypatch, **env):
        import install as _i
        from targets.codex_target import CodexAdapter

        for k, v in env.items():
            monkeypatch.setenv(k, v)
        captured: dict = {}
        adapter = CodexAdapter()
        monkeypatch.setattr(adapter, "register_mcp", lambda servers: captured.update(servers))
        monkeypatch.setattr(_i, "_detect_venv", lambda: None)
        adapter.register_hooks_utils("default")
        return captured["agentihooks"]

    @pytest.mark.feature("mcp-http-registration")
    def test_the_caller_headers_reach_codex_as_variables_it_reads_itself(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from scripts.targets.codex_target import codex_mcp_entry

        entry, reason = codex_mcp_entry("agentihooks", self._entry(monkeypatch, AGENTIHOOKS_MCP_TRANSPORT="http"))
        assert reason == ""
        assert entry is not None
        assert entry["url"] == "http://localhost:8642/mcp"
        assert entry["http_headers"] == {"x-agentihooks-target": "codex"}
        assert entry["env_http_headers"]["x-agentihooks-swarm"] == "AGENTIHOOKS_SWARM"
        assert entry["env_http_headers"]["x-agentihooks-swarm-task"] == "AGENTIHOOKS_SWARM_TASK"
        assert "command" not in entry

    def test_url_mode_defaults_to_http_on_loopback(self, monkeypatch):
        entry = self._entry(monkeypatch, AGENTIHOOKS_MCP_TRANSPORT="streamable-http")
        assert entry["url"] == "http://localhost:8642/mcp"

    def test_url_mode_honours_mcp_scheme(self, monkeypatch):
        """An operator fronting the daemon with TLS needs https — the scheme is
        a knob on both targets, not a literal on one of them."""
        entry = self._entry(
            monkeypatch,
            AGENTIHOOKS_MCP_TRANSPORT="streamable-http",
            MCP_SCHEME="https",
            MCP_HOST="mcp.internal",
            MCP_PORT="9443",
        )
        assert entry["url"] == "https://mcp.internal:9443/mcp"


@pytest.mark.feature("mcp-composition-root")
@pytest.mark.parametrize("transport", [None, "http", "sse", "streamable-http", "streamable_http"])
def test_real_codex_registration_uses_http(
    adapter: CodexAdapter, monkeypatch: pytest.MonkeyPatch, transport: str | None
) -> None:
    if transport is None:
        monkeypatch.delenv("AGENTIHOOKS_MCP_TRANSPORT", raising=False)
    else:
        monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", transport)
    monkeypatch.delenv("MCP_TRANSPORT", raising=False)
    path = adapter.home() / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('[mcp_servers.hooks-utils]\ncommand = "/venv/bin/python"\nargs = ["-m", "hooks.mcp"]\n')
    adapter.register_hooks_utils("default")
    entries = adapter._load_toml(path)["mcp_servers"]
    assert "hooks-utils" not in entries
    assert entries["agentihooks"]["url"] == "http://localhost:8642/mcp"
    assert entries["agentihooks"]["env_http_headers"]["x-agentihooks-swarm"] == "AGENTIHOOKS_SWARM"
    assert "command" not in entries["agentihooks"]


@pytest.mark.feature("mcp-composition-root")
def test_real_codex_refuses_stdio_before_writing(adapter: CodexAdapter, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", "stdio")
    path = adapter.home() / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    before = '[mcp_servers.keep]\ncommand = "node"\n'
    path.write_text(before)
    with pytest.raises(SystemExit):
        adapter.register_hooks_utils("default")
    assert path.read_text() == before


class TestTeardown:
    def _full_install(self, adapter, tmp_path):
        adapter.write_settings({"features": {"hooks": True}})
        adapter.register_mcp({"agentihooks": {"command": "/usr/bin/python", "args": ["-m", "hooks.mcp"]}})
        cmds_src = tmp_path / "commands"
        cmds_src.mkdir(exist_ok=True)
        (cmds_src / "review.md").write_text("---\ndescription: X\n---\n\nbody\n")
        adapter.install_features("commands", [("bundle", cmds_src)], lambda p: p.suffix == ".md")
        prof = tmp_path / "prof"
        prof.mkdir(exist_ok=True)
        (prof / "CLAUDE.md").write_text("persona")
        adapter.install_persona([("p", prof)], ["p"], None)

    def test_removes_own_artifacts(self, adapter, tmp_path):
        self._full_install(adapter, tmp_path)
        adapter.teardown()
        home = codex_home()
        assert not (home / "agentihooks-hook.sh").exists()
        assert not (home / "hooks.json").exists()
        assert not (home / "AGENTS.md").exists()
        assert not (home / "prompts" / "review.md").exists()
        text = (home / "config.toml").read_text()
        assert "agentihooks" not in text
        assert "agentihooks" not in text
        assert "notify" not in text
        assert "project_doc_max_bytes" not in text
        assert not (home / ".agentihooks-managed.json").exists()
        assert install._global_record(install._load_state(), "codex").get("managed_mcp") is None

    def test_legacy_install_without_sidecar_tears_down(self, adapter):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text(
            'approval_policy = "never"\n\n[agentihooks.managed]\napproval_policy = "never"\n'
        )
        adapter.teardown()
        assert "approval_policy" not in adapter._load_toml(home / "config.toml")

    def test_unrecorded_approval_policy_stays_with_a_warning(self, adapter, capsys):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text('approval_policy = "never"\n')
        adapter.teardown()
        assert adapter._load_toml(home / "config.toml")["approval_policy"] == "never"
        assert (
            "  [!!] no managed-key record — approval_policy/sandbox_mode left as-is; review them "
            '(a torn-down bypass install would have set "never"/"danger-full-access").'
        ) in capsys.readouterr().out

    def test_preserves_operator_content(self, adapter, tmp_path):
        import tomlkit

        self._full_install(adapter, tmp_path)
        home = codex_home()
        doc = tomlkit.parse((home / "config.toml").read_text())
        doc["model"] = "gpt-5.6"
        doc["approval_policy"] = "untrusted"  # hand-edit ON a managed key
        (home / "config.toml").write_text(tomlkit.dumps(doc))
        hooks_doc = json.loads((home / "hooks.json").read_text())
        hooks_doc["hooks"]["PreToolUse"].append({"hooks": [{"type": "command", "command": "/usr/bin/operator-hook"}]})
        (home / "hooks.json").write_text(json.dumps(hooks_doc))
        agents_md = home / "AGENTS.md"
        agents_md.write_text(agents_md.read_text() + "\n## operator tail\n")

        adapter.teardown()

        text = (home / "config.toml").read_text()
        assert 'model = "gpt-5.6"' in text
        assert 'approval_policy = "untrusted"' in text
        assert "sandbox_mode" not in text  # unedited managed key withdrawn
        hooks_doc = json.loads((home / "hooks.json").read_text())
        cmds = [h["command"] for g in hooks_doc["hooks"]["PreToolUse"] for h in g["hooks"]]
        assert cmds == ["/usr/bin/operator-hook"]
        assert "## operator tail" in agents_md.read_text()
        assert "managed-by: agentihooks" not in agents_md.read_text()

    def test_idempotent_on_clean_home(self, adapter):
        adapter.teardown()
        adapter.teardown()


class TestStartFileLimit:
    """An install writes the start file limit only where no operator set one, and a removal takes out only its own."""

    LIMIT = "project_doc_max_bytes"

    def _set(self, value: int | None) -> None:
        """The operator sets the limit in the config by hand, or deletes its line."""
        config = codex_home() / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        doc = CodexAdapter._load_toml(config)
        doc.pop(self.LIMIT, None)
        if value is not None:
            doc[self.LIMIT] = value
        CodexAdapter._dump_toml(config, doc)

    def _limit(self) -> int | None:
        return CodexAdapter._load_toml(codex_home() / "config.toml").get(self.LIMIT)

    def _install(self, adapter: CodexAdapter, size: int = 1_000) -> int:
        """Install a persona of about ``size`` bytes; the size of the start file it left."""
        header, footer = adapter.markers
        adapter.write_settings({"approval_policy": "never"})
        adapter.write_instructions(f"{header}\n{'x' * size}\n{footer}\n", ["p"])
        return len((codex_home() / "AGENTS.md").read_bytes())

    def _forget(self) -> None:
        """Leave the record as an install before this rule left it: without the limit."""
        path = codex_home() / ".agentihooks-managed.json"
        record = json.loads(path.read_text())
        record.pop(self.LIMIT, None)
        path.write_text(json.dumps(record))

    @pytest.mark.feature("codex-start-file-limit-owner")
    def test_a_fresh_install_sets_the_limit_raises_it_and_removes_it(self, adapter: CodexAdapter) -> None:
        self._install(adapter)
        assert self._limit() == 65_536
        size = self._install(adapter, 100_000)
        assert self._limit() == int(size * 1.25)
        adapter.teardown()
        assert self._limit() is None

    @pytest.mark.feature("codex-start-file-limit-owner")
    @pytest.mark.parametrize("value", [20_000, 65_536, 200_000])
    def test_a_limit_the_operator_set_before_the_install_stays(self, adapter: CodexAdapter, value: int) -> None:
        self._set(value)
        for size in (1_000, 1_000, 100_000):
            self._install(adapter, size)
            assert self._limit() == value
        adapter.teardown()
        assert self._limit() == value

    @pytest.mark.feature("codex-start-file-limit-owner")
    @pytest.mark.parametrize("value", [20_000, 200_000])
    @pytest.mark.parametrize("again", [False, True])
    def test_a_limit_the_operator_set_after_an_install_stays(
        self, adapter: CodexAdapter, value: int, again: bool
    ) -> None:
        self._install(adapter)
        self._set(value)
        if again:
            self._install(adapter)
        adapter.teardown()
        assert self._limit() == value

    @pytest.mark.feature("codex-start-file-limit-owner")
    def test_the_install_sets_the_limit_again_once_the_operator_deleted_his(
        self, adapter: CodexAdapter, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._set(20_000)
        self._install(adapter)
        self._set(None)
        self._install(adapter)
        assert self._limit() == 65_536
        self._set(None)
        capsys.readouterr()
        adapter.teardown()
        assert self.LIMIT not in capsys.readouterr().out

    @pytest.mark.feature("codex-start-file-limit-owner")
    @pytest.mark.parametrize("again", [False, True])
    def test_the_limit_of_an_install_without_a_record_is_its_own(self, adapter: CodexAdapter, again: bool) -> None:
        self._install(adapter, 100_000)
        self._forget()
        if again:
            size = self._install(adapter, 200_000)
            assert self._limit() == int(size * 1.25)
        adapter.teardown()
        assert self._limit() is None

    @pytest.mark.feature("codex-start-file-limit-owner")
    def test_the_limit_alone_on_record_keeps_the_warning_about_the_posture(
        self, adapter: CodexAdapter, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self._set(20_000)
        config = codex_home() / "config.toml"
        config.write_text(f'approval_policy = "never"\n{config.read_text()}')
        adapter.write_instructions("\n".join(adapter.markers), ["p"])
        adapter.teardown()
        assert "review them" in capsys.readouterr().out
        assert self._limit() == 20_000


class TestTeardownDestructiveEdges:
    def test_header_without_footer_preserves_whole_file_as_backup(self, adapter):
        """The managed region cannot be separated — deleting would destroy the
        operator tail below the missing marker."""
        from scripts.targets.codex_target import _MANAGED_HEADER

        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "AGENTS.md").write_text(_MANAGED_HEADER + "\nmanaged\n\nMY OWN NOTES\n")
        adapter.teardown()
        assert not (home / "AGENTS.md").exists()
        baks = list(home.glob("AGENTS*.bak*"))
        assert baks and any("MY OWN NOTES" in b.read_text() for b in baks)

    def test_unrecorded_operator_hooks_utils_survives(self, adapter, capsys):
        """A name collision alone must not delete the operator's server."""
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text('[mcp_servers.agentihooks]\ncommand = "/opt/operator-own-tool/bin/server"\n')
        adapter.teardown()
        assert "operator-own-tool" in (home / "config.toml").read_text()
        assert "review it" in capsys.readouterr().out

    def test_unrecorded_but_content_verified_hooks_utils_removed(self, adapter):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text(
            '[mcp_servers.agentihooks]\ncommand = "/usr/bin/python"\nargs = ["-m", "hooks.mcp"]\n'
        )
        adapter.teardown()
        assert "hooks.mcp" not in (home / "config.toml").read_text()

    def test_missing_managed_record_warns_and_keeps_permissive_values(self, adapter, capsys):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text('approval_policy = "never"\nsandbox_mode = "danger-full-access"\n')
        adapter.teardown()
        text = (home / "config.toml").read_text()
        assert 'approval_policy = "never"' in text
        out = capsys.readouterr().out
        assert "review them" in out
        assert "[RM] Removed from" not in out

    def test_unparseable_hooks_json_backed_up_not_deleted(self, adapter, capsys):
        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "hooks.json").write_text('{"hooks": {"X": [{"command": "operator_hook_i_care_about"}]}],,,')
        adapter.teardown()
        assert not (home / "hooks.json").exists()
        baks = list(home.glob("hooks*.bak*"))
        assert baks and any("operator_hook_i_care_about" in b.read_text() for b in baks)


def _hooks_file(home, session_start):
    home.mkdir(parents=True, exist_ok=True)
    doc = {"hooks": {"Notes": "kept", "SessionStart": session_start, "Stop": [_own_group(home), _HERDR]}}
    (home / "hooks.json").write_text(json.dumps(doc, indent=2))
    return home / "hooks.json"


def _own_group(home):
    return {"hooks": [{"type": "command", "command": str(home / "agentihooks-hook.sh")}]}


_HERDR = {"hooks": [{"command": "bash herdr-agent-state.sh session", "timeout": 10, "type": "command"}]}


class TestRestoreHookOrder:
    def test_a_drifted_file_gets_the_agentihooks_group_back_first(self, adapter):
        from scripts.targets.codex_target import restore_hook_order

        home = codex_home()
        path = _hooks_file(home, [_HERDR, _own_group(home)])

        assert restore_hook_order(home) == ["SessionStart"]
        assert json.loads(path.read_text())["hooks"] == {
            "Notes": "kept",
            "SessionStart": [_own_group(home), _HERDR],
            "Stop": [_own_group(home), _HERDR],
        }

    def test_every_drifted_event_is_restored(self, adapter):
        from scripts.targets.codex_target import restore_hook_order

        home = codex_home()
        path = _hooks_file(home, [_HERDR, _own_group(home)])
        doc = json.loads(path.read_text())
        doc["hooks"]["Stop"].reverse()
        path.write_text(json.dumps(doc))

        assert restore_hook_order(home) == ["SessionStart", "Stop"]
        assert json.loads(path.read_text())["hooks"]["Stop"] == [_own_group(home), _HERDR]

    def test_a_restored_order_is_trusted_at_its_new_positions(self, adapter):
        import tomllib

        from scripts.targets.codex_hook_trust import hook_hash
        from scripts.targets.codex_target import restore_hook_order

        home = codex_home()
        path = _hooks_file(home, [_HERDR, _own_group(home)])
        (home / "config.toml").write_text(f'[hooks.state."{path}:session_start:0:0"]\nenabled = true\n')

        assert restore_hook_order(home) == ["SessionStart"]
        state = tomllib.loads((home / "config.toml").read_text())["hooks"]["state"]
        ours, herdr = _own_group(home)["hooks"][0], _HERDR["hooks"][0]
        assert state == {
            f"{path}:session_start:0:0": {"enabled": True, "trusted_hash": hook_hash("SessionStart", None, ours)},
            f"{path}:session_start:1:0": {"trusted_hash": hook_hash("SessionStart", None, herdr)},
            f"{path}:stop:0:0": {"trusted_hash": hook_hash("Stop", None, ours)},
            f"{path}:stop:1:0": {"trusted_hash": hook_hash("Stop", None, herdr)},
        }

    def test_an_approved_order_writes_no_trust(self, adapter):
        from scripts.targets.codex_target import restore_hook_order

        home = codex_home()
        _hooks_file(home, [_own_group(home), _HERDR])

        assert restore_hook_order(home) == []
        assert "hooks" not in CodexAdapter._load_toml(home / "config.toml")

    @pytest.mark.parametrize(
        ("environ", "expected"),
        [
            ({"CODEX_HOME": " ~/cx , /other", "HOME": "/h"}, "~/cx"),
            ({"HOME": "/h"}, "/h/.codex"),
            ({}, "~/.codex"),
        ],
    )
    def test_the_codex_home_comes_from_the_given_environment(self, environ, expected):
        assert codex_home(environ) == Path(expected).expanduser()

    def test_an_approved_file_is_left_untouched(self, adapter):
        from scripts.targets.codex_target import restore_hook_order

        home = codex_home()
        path = _hooks_file(home, [_own_group(home), _HERDR])
        before = (path.read_text(), path.stat().st_mtime_ns)

        assert restore_hook_order(home) == []
        assert (path.read_text(), path.stat().st_mtime_ns) == before

    def test_a_rendered_home_restores_the_operator_file_through_its_link(self, adapter, tmp_path):
        from scripts.targets.codex_target import restore_hook_order

        operator = codex_home()
        path = _hooks_file(operator, [_HERDR, _own_group(operator)])
        rendered = tmp_path / "profiles" / "engineer" / "codex"
        rendered.mkdir(parents=True)
        (rendered / "hooks.json").symlink_to(path)

        assert restore_hook_order(rendered) == ["SessionStart"]
        assert (rendered / "hooks.json").is_symlink()
        assert json.loads(path.read_text())["hooks"]["SessionStart"] == [_own_group(operator), _HERDR]
        for home, hooks in ((rendered, rendered / "hooks.json"), (path.parent, path)):
            state = CodexAdapter._load_toml(home / "config.toml")["hooks"]["state"]
            assert sorted(state) == sorted(
                f"{hooks}:{event}:{group}:0" for event in ("session_start", "stop") for group in (0, 1)
            )

    @pytest.mark.parametrize("text", [None, "{not json", '{"hooks": []}'])
    def test_a_missing_or_unreadable_file_is_left_alone(self, adapter, text):
        from scripts.targets.codex_target import restore_hook_order

        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        if text is not None:
            (home / "hooks.json").write_text(text)

        assert restore_hook_order(home) == []
        assert (home / "hooks.json").exists() is (text is not None)

    def test_the_restored_file_matches_what_init_writes(self, adapter):
        from scripts.targets.codex_target import restore_hook_order

        home = codex_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "hooks.json").write_text(json.dumps({"hooks": {"SessionStart": [_HERDR]}}))
        adapter.write_settings({})
        installed = (home / "hooks.json").read_text()
        doc = json.loads(installed)
        doc["hooks"]["SessionStart"].reverse()
        (home / "hooks.json").write_text(json.dumps(doc, indent=2))

        assert restore_hook_order(home) == ["SessionStart"]
        assert (home / "hooks.json").read_text() == installed


class TestDoctorInboxTransport:
    def test_doctor_names_the_default_transport_and_the_rollback(self, adapter, capsys):
        adapter.doctor()
        lines = capsys.readouterr().out.splitlines()
        assert lines[-1] == (
            "  [--] Codex inbox transport: swarm create stores app_server; roll a swarm back "
            "with: agentihooks swarm <id> set codex-inbox-transport=legacy"
        )
