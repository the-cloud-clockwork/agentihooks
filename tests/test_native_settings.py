import json
from pathlib import Path
from typing import Any

import pytest

from scripts import codex_status_line
from scripts import native_settings as ns
from scripts.targets._common import _install_module
from tests.codex_status_line import ORDERED


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def layers(tmp_path, monkeypatch):
    install = _install_module()
    monkeypatch.setattr(install, "_detect_venv", lambda: tmp_path / "venv" / "bin" / "python")
    bundle = tmp_path / "bundle"
    _write(bundle / ".claude" / "settings.overrides.json", json.dumps({"env": {"LAYER": "bundle", "B": "1"}}))
    role = bundle / "profiles" / "ns-role"
    _write(role / "profile.yml", "name: ns-role\n")
    hook = {"Stop": [{"hooks": [{"type": "command", "command": "bash hooks/stop.sh"}]}]}
    _write(role / ".claude" / "settings.overrides.json", json.dumps({"env": {"LAYER": "role"}, "hooks": hook}))
    _write(role / "hooks" / "stop.sh", "true\n")
    extra = bundle / "profiles" / "ns-extra"
    _write(extra / "profile.yml", "name: ns-extra\n")
    _write(extra / ".claude" / "settings.overrides.json", json.dumps({"env": {"LAYER": "extra"}}))
    install._save_state({"bundle": {"path": str(bundle)}})
    return {"install": install, "bundle": bundle, "role": role, "extra": extra}


def test_layers_merge_in_order_and_each_is_announced(layers):
    said = []
    doc = ns.native_settings("claude", [("ns-role", layers["role"])], ("ns-extra", layers["extra"]), say=said.append)
    assert doc["env"]["LAYER"] == "extra"
    assert doc["env"]["B"] == "1"
    assert said == [
        f"Applied bundle overrides: {layers['bundle'] / '.claude' / 'settings.overrides.json'}",
        f"Applied profile overrides: {layers['role'] / '.claude' / 'settings.overrides.json'}",
        "Applied settings-profile overlay: ns-extra (bundle)",
    ]


def test_claude_hook_paths_resolve_against_their_layer(layers):
    doc = ns.native_settings("claude", [("ns-role", layers["role"])], None, say=lambda *_: None)
    commands = [h["command"] for group in doc["hooks"]["Stop"] for h in group["hooks"]]
    assert f"bash {(layers['role'] / 'hooks' / 'stop.sh').resolve()}" in commands
    assert "bash hooks/stop.sh" not in commands


def test_other_targets_keep_hook_paths_as_written(layers):
    _write(layers["role"] / ".codex" / "config.overrides.toml", '[hooks]\ncommand = "bash hooks/stop.sh"\n')
    doc = ns.native_settings("codex", [("ns-role", layers["role"])], None, say=lambda *_: None)
    assert doc["hooks"]["command"] == "bash hooks/stop.sh"


def test_a_layer_creates_the_tables_a_target_lacks(layers):
    layer = '[env]\nLAYER = "role"\n\n[permissions]\ndeny = ["Bash(rm:*)"]\n'
    _write(layers["role"] / ".codex" / "config.overrides.toml", layer)
    doc = ns.native_settings("codex", [("ns-role", layers["role"])], None, say=lambda *_: None)
    assert doc["env"] == {"LAYER": "role"}
    assert doc["permissions"] == {"deny": ["Bash(rm:*)"]}


@pytest.mark.feature("codex-status-line-mandatory")
def test_no_layer_overrides_the_codex_status_line(layers: dict[str, Any]) -> None:
    for root, name in ((layers["bundle"], "bundle"), (layers["role"], "role"), (layers["extra"], "extra")):
        layer = f'[tui]\nstatus_line = ["{name}"]\n{name} = true\n'
        _write(root / ".codex" / "config.overrides.toml", layer)
    doc = ns.native_settings("codex", [("ns-role", layers["role"])], ("ns-extra", layers["extra"]), say=lambda *_: None)
    assert doc["tui"] == {"status_line": ORDERED, "bundle": True, "role": True, "extra": True}


@pytest.mark.feature("codex-status-line-mandatory")
@pytest.mark.parametrize(
    ("doc", "tui"),
    [
        ({"k": 1}, {"status_line": ["b", "a"]}),
        ({"k": 1, "tui": {"status_line": ["a", "b"], "theme": "his"}}, {"status_line": ["b", "a"], "theme": "his"}),
    ],
)
def test_the_base_line_wins_and_every_other_key_stays(doc: dict[str, Any], tui: dict[str, Any]) -> None:
    base = {"tui": {"status_line": ["b", "a"], "theme": "base"}}
    assert codex_status_line.apply(doc, base, "codex") == {"k": 1, "tui": tui}


@pytest.mark.feature("codex-status-line-mandatory")
@pytest.mark.parametrize(
    ("base", "target"),
    [
        ({"tui": {"status_line": ["b"]}}, "claude"),
        ({"tui": {"status_line": ["b"]}}, "copilot"),
        ({}, "codex"),
        ({"tui": {}}, "codex"),
    ],
)
def test_another_harness_or_a_base_without_a_line_changes_nothing(base: dict[str, Any], target: str) -> None:
    assert codex_status_line.apply({"tui": {"status_line": ["a"]}}, base, target) == {"tui": {"status_line": ["a"]}}


def test_the_base_layer_carries_the_detected_python(layers, tmp_path):
    doc = ns.native_settings("claude", [("ns-role", layers["role"])], None, say=lambda *_: None)
    assert str(tmp_path / "venv" / "bin" / "python") in json.dumps(doc)
    assert "__PYTHON__" not in json.dumps(doc)


def test_without_a_say_the_installer_prints(layers, capsys):
    ns.native_settings("claude", [("ns-role", layers["role"])], None)
    assert "Applied profile overrides: " in capsys.readouterr().out


def test_the_settings_profile_decides_langfuse_tracing(layers):
    _write(layers["extra"] / "profile.yml", "name: ns-extra\notel:\n  langfuse:\n    enabled: true\n")
    doc = ns.native_settings("codex", [("ns-role", layers["role"])], ("ns-extra", layers["extra"]), say=lambda *_: None)
    assert doc["_agentihooks"]["env"]["AGENTIHOOKS_LANGFUSE_ENABLED"] == "1"
