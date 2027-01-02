import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from hooks import config
from scripts.feature_checks import compaction_first_install as first_install

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
COMMAND = "cd /package && /venv/bin/python -m hooks"
GATE = """#!/usr/bin/env bash
: stands in for python -m hooks
event=$(cat)
marker="$HOME/closed"
case "$event" in
  *'"source": "compact"'*) touch "$marker" ;;
  *'"command": "agentihooks compaction brief"'*) OPENS ;;
  *PreToolUse*) if REFUSES; then echo "run agentihooks compaction brief" >&2; exit 2; fi ;;
esac
"""


def wired(command: str) -> dict[str, Any]:
    return {event: [{"hooks": [{"type": "command", "command": command}]}] for event in first_install.WIRED}


def claude(root: Path, **changed: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "autoCompactWindow": 633_000,
        "idleCompaction": False,
        "env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "633000", "DISABLE_AUTO_COMPACT": "0"},
        "hooks": wired(COMMAND),
    }
    doc.update(changed)
    (root / ".claude").mkdir(exist_ok=True)
    (root / ".claude/settings.json").write_text(json.dumps(doc))
    return doc


def codex(root: Path, config: str = "model_auto_compact_token_limit = 600000\n[features]\nhooks = true\n") -> Path:
    home = root / ".codex"
    home.mkdir(exist_ok=True)
    wrapper = home / "agentihooks-hook.sh"
    wrapper.write_text("#!/usr/bin/env bash\nAGENTIHOOKS_TARGET=codex exec /venv/bin/python -m hooks\n")
    (home / "config.toml").write_text(config)
    hooks = wired(str(wrapper))
    hooks["PreToolUse"][0]["hooks"][0]["command"] += " PreToolUse"
    (home / "hooks.json").write_text(json.dumps({"hooks": hooks}))
    return home


def without(doc: dict[str, Any], *path: str) -> dict[str, Any]:
    changed = copy.deepcopy(doc)
    inner = changed
    for key in path[:-1]:
        inner = inner[key]
    del inner[path[-1]]
    return changed


@pytest.mark.feature("compaction-first-install")
def test_what_a_first_install_wrote_for_both_harnesses_reads_clean(tmp_path: Path) -> None:
    claude(tmp_path)
    codex(tmp_path)
    assert first_install.TARGETS == ("claude", "codex")
    assert {"SessionStart", "UserPromptSubmit", "PreToolUse", "PreCompact"} == set(first_install.WIRED)
    assert [first_install.faults(tmp_path, target, 600) for target in first_install.TARGETS] == [[], []]


@pytest.mark.feature("compaction-first-install")
@pytest.mark.parametrize(
    ("path", "named"),
    [
        (("autoCompactWindow",), "autoCompactWindow"),
        (("env", "CLAUDE_CODE_AUTO_COMPACT_WINDOW"), "CLAUDE_CODE_AUTO_COMPACT_WINDOW"),
        (("env", "DISABLE_AUTO_COMPACT"), "DISABLE_AUTO_COMPACT"),
        (("idleCompaction",), "idleCompaction"),
        (("hooks", "SessionStart"), "SessionStart"),
        (("hooks", "UserPromptSubmit"), "UserPromptSubmit"),
        (("hooks", "PreToolUse"), "PreToolUse"),
        (("hooks", "PreCompact"), "PreCompact"),
    ],
)
def test_each_piece_a_claude_code_install_misses_is_named(tmp_path: Path, path: tuple[str, ...], named: str) -> None:
    (tmp_path / ".claude/settings.json").write_text(json.dumps(without(claude(tmp_path), *path)))
    found = first_install.faults(tmp_path, "claude", 600)
    assert len(found) == 1
    assert found[0].startswith("claude: ") and named in found[0]


@pytest.mark.feature("compaction-first-install")
@pytest.mark.parametrize(
    ("changed", "named"),
    [
        ({"autoCompactWindow": 933_000}, "autoCompactWindow"),
        ({"autoCompactWindow": 633_000.0}, "autoCompactWindow"),
        ({"env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "933000", "DISABLE_AUTO_COMPACT": "0"}}, "AUTO_COMPACT_WINDOW"),
        ({"env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "633000", "DISABLE_AUTO_COMPACT": "1"}}, "DISABLE_AUTO_COMPACT"),
        ({"idleCompaction": True}, "idleCompaction"),
        ({"idleCompaction": 0}, "idleCompaction"),
        ({"hooks": {**wired(COMMAND), "PreCompact": [{"hooks": [{"type": "command", "command": "true"}]}]}}, "PreCom"),
    ],
)
def test_a_wrong_value_of_a_claude_code_install_is_named(tmp_path: Path, changed: dict[str, Any], named: str) -> None:
    claude(tmp_path, **changed)
    found = first_install.faults(tmp_path, "claude", 600)
    assert len(found) == 1 and named in found[0]


@pytest.mark.feature("compaction-first-install")
def test_the_limit_asked_for_decides_what_reads_clean(tmp_path: Path) -> None:
    claude(tmp_path)
    codex(tmp_path)
    assert len(first_install.faults(tmp_path, "claude", 400)) == 2
    assert len(first_install.faults(tmp_path, "codex", 400)) == 1


@pytest.mark.feature("compaction-first-install")
@pytest.mark.parametrize(
    ("config", "named"),
    [
        ("[features]\nhooks = true\n", "model_auto_compact_token_limit"),
        ("model_auto_compact_token_limit = 900000\n[features]\nhooks = true\n", "model_auto_compact_token_limit"),
        ("model_auto_compact_token_limit = 600000\n", "features.hooks"),
        ("model_auto_compact_token_limit = 600000\n[features]\nhooks = false\n", "features.hooks"),
    ],
)
def test_each_piece_a_codex_install_misses_is_named(tmp_path: Path, config: str, named: str) -> None:
    codex(tmp_path, config)
    found = first_install.faults(tmp_path, "codex", 600)
    assert len(found) == 1
    assert found[0].startswith("codex: ") and named in found[0]


@pytest.mark.feature("compaction-first-install")
@pytest.mark.parametrize("event", ["SessionStart", "UserPromptSubmit", "PreToolUse", "PreCompact"])
def test_a_codex_hook_event_that_is_not_wired_is_named(tmp_path: Path, event: str) -> None:
    hooks = codex(tmp_path) / "hooks.json"
    hooks.write_text(json.dumps(without(json.loads(hooks.read_text()), "hooks", event)))
    found = first_install.faults(tmp_path, "codex", 600)
    assert len(found) == 1 and event in found[0]


@pytest.mark.feature("compaction-first-install")
def test_a_codex_hook_whose_wrapper_is_gone_counts_as_not_wired(tmp_path: Path) -> None:
    (codex(tmp_path) / "agentihooks-hook.sh").unlink()
    assert len(first_install.faults(tmp_path, "codex", 600)) == len(first_install.WIRED)


@pytest.mark.feature("compaction-first-install")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_home_nothing_was_installed_into_is_one_fault_not_a_crash(tmp_path: Path, target: str) -> None:
    found = first_install.faults(tmp_path, target, 600)
    assert len(found) == 1 and found[0].startswith(f"{target}: ")
    claude(tmp_path)
    (tmp_path / ".claude/settings.json").write_text("{")
    assert len(first_install.faults(tmp_path, "claude", 600)) == 1


@pytest.mark.feature("compaction-first-install")
@pytest.mark.parametrize("text", ["[]", "null", '{"env": "x"}', '{"env": 1}'])
def test_a_settings_file_of_another_shape_is_one_fault_not_a_crash(tmp_path: Path, text: str) -> None:
    claude(tmp_path)
    (tmp_path / ".claude/settings.json").write_text(text)
    found = first_install.faults(tmp_path, "claude", 600)
    assert len(found) == 1 and "cannot be read" in found[0]


def gate(root: Path, opens: str, refuses: str) -> Path:
    script = root / "hook.sh"
    script.write_text(GATE.replace("OPENS", opens).replace("REFUSES", refuses))
    script.chmod(0o755)
    claude(root, hooks=wired(f"{script} -m hooks"))
    (codex(root) / "hooks.json").write_text(json.dumps({"hooks": wired(str(script))}))
    return script


@pytest.mark.feature("compaction-first-install")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_the_gate_of_an_install_closes_after_a_compaction_and_opens_on_the_brief(tmp_path: Path, target: str) -> None:
    gate(tmp_path, 'rm -f "$marker"', '[[ -e "$marker" ]]')
    assert first_install.gate(tmp_path, target) == []
    assert not (tmp_path / "closed").exists()


@pytest.mark.feature("compaction-first-install")
@pytest.mark.parametrize(
    ("opens", "refuses", "named"),
    [
        ('rm -f "$marker"', "false", "not refused after a compaction"),
        (":", '[[ -e "$marker" ]]', "still refused after the brief"),
        ('rm -f "$marker"', "true", "refused before any compaction"),
    ],
)
def test_a_gate_that_does_not_hold_is_named(tmp_path: Path, opens: str, refuses: str, named: str) -> None:
    gate(tmp_path, opens, refuses)
    found = first_install.gate(tmp_path, "claude")
    assert found and all(fault.startswith("claude: ") for fault in found)
    assert any(named in fault for fault in found)


@pytest.mark.feature("compaction-first-install")
def test_the_hooks_of_the_gate_run_with_the_root_as_their_home_and_no_setting_of_this_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "hook.sh"
    script.write_text('#!/usr/bin/env bash\ncat > /dev/null\nenv >> "$HOME/seen"\n')
    script.chmod(0o755)
    claude(tmp_path, hooks=wired(str(script)))
    for name in ("AGENTIHOOKS_AUTO_COMPACT_AT", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.setenv(name, "elsewhere")
    first_install.gate(tmp_path, "claude")
    seen = (tmp_path / "seen").read_text()
    assert f"HOME={tmp_path}\n" in seen
    assert "elsewhere" not in seen


@pytest.mark.feature("compaction-first-install")
def test_the_command_prints_each_fault_and_fails_on_one(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    gate(tmp_path, 'rm -f "$marker"', '[[ -e "$marker" ]]')
    assert first_install.main(["--root", str(tmp_path), "--limit", "600", "--gate"]) == 0
    assert capsys.readouterr().out.count("reads clean") == 2
    claude(tmp_path, idleCompaction=True)
    assert first_install.main(["--root", str(tmp_path), "--target", "claude", "--limit", "600", "--gate"]) == 1
    printed = capsys.readouterr().out
    assert "idleCompaction" in printed and "reads clean" not in printed
    assert first_install.main(["--root", str(tmp_path), "--target", "codex", "--limit", "400"]) == 1
    assert "model_auto_compact_token_limit" in capsys.readouterr().out


@pytest.mark.feature("compaction-first-install")
def test_with_no_limit_the_command_wants_the_shipped_default_and_not_the_one_of_the_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def install(thousands: int) -> None:
        window = thousands * 1000 + 33_000
        env = {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(window), "DISABLE_AUTO_COMPACT": "0"}
        claude(tmp_path, autoCompactWindow=window, env=env)
        codex(tmp_path, f"model_auto_compact_token_limit = {thousands * 1000}\n[features]\nhooks = true\n")

    shipped = config.DEFAULT_AUTO_COMPACT_AT
    monkeypatch.setattr(config, "AUTO_COMPACT_AT", shipped - 50)
    install(shipped)
    assert first_install.main(["--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out.count("reads clean") == 2
    install(shipped - 50)
    for target, named in (("claude", "autoCompactWindow"), ("codex", "model_auto_compact_token_limit")):
        assert first_install.main(["--root", str(tmp_path), "--target", target]) == 1
        assert named in capsys.readouterr().out
    claude(tmp_path, autoCompactWindow=None)
    assert first_install.main(["--root", str(tmp_path), "--target", "claude"]) == 1
    assert "autoCompactWindow is None" in capsys.readouterr().out


@pytest.mark.feature("compaction-first-install")
def test_what_this_code_writes_into_an_empty_home_reads_clean() -> None:
    assert first_install.check()


@pytest.mark.feature("compaction-first-install")
def test_the_gate_run_installs_the_built_wheel_into_an_empty_home_for_each_harness() -> None:
    job = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["install-smoke"]
    names = [step.get("name") for step in job["steps"]]
    step = job["steps"][names.index("First install into an empty home")]
    assert names.index("Install the wheel into a clean venv") < names.index("First install into an empty home")
    assert step["env"] == {"AGENTIHOOKS_MCP_SUPERVISOR": "none"}
    run = step["run"]
    assert "for target in claude codex; do" in run
    assert 'mkdir "$root"' in run
    assert '/install-smoke-venv/bin/agentihooks" init --target "$target" --herdr no < /dev/null' in run
    assert 'HOME="$root"' in run and "-u CLAUDE_CONFIG_DIR -u CODEX_HOME" in run
    assert '-m scripts.feature_checks.compaction_first_install --root "$root" --target "$target" --gate' in run
    assert "--limit" not in run
    assert "|| true" not in run and "continue-on-error" not in step
