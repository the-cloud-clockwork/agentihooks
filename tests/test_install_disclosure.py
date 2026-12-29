import tomllib
from pathlib import Path
from typing import Any

import pytest

from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_native_install import _install, _persona
from tests.profiles.test_native_install import machine as machine
from tests.test_profile_render import world as world


@pytest.mark.feature("global-disclosure-install")
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_global_install_routes_path_rules_and_keeps_operator_text(
    machine: Any, doctrine_world: dict[str, Path], enabled: bool, target: str
) -> None:
    if enabled:
        disclose(doctrine_world["profiles"])
    _install(machine, target)
    persona = _persona(target)
    original = persona.read_text()
    persona.write_text(original + "\nOPERATOR TAIL\n")
    _install(machine, target)
    text = persona.read_text()
    if enabled or target == "codex":
        assert text.endswith("\nOPERATOR TAIL\n")
    assert text.count("SECURITY FLOOR MARKER") == 1
    assert text.count("PACKAGE ROLE MARKER") == 1
    if target == "claude":
        rules = {path.name: path.read_text() for path in (persona.parent / "rules").glob("*.md")}
        assert "PYTHON RULE MARKER" in rules["python-files.md"]
        assert ("PYTHON RULE MARKER" in text) is False
        assert ("credentials.md" in rules) is not enabled
        assert ("INTRO MARKER" in text) is not enabled
        if enabled:
            assert all("paths:" in rule for rule in rules.values())
    else:
        config = tomllib.loads((persona.parent / "config.toml").read_text())
        if enabled:
            assert len(persona.read_bytes()) < 32_768
            assert "project_doc_max_bytes" not in config
        else:
            assert config["project_doc_max_bytes"] >= 65_536


@pytest.mark.feature("global-disclosure-install")
def test_switching_to_disclosure_removes_only_managed_always_rules(
    machine: Any, doctrine_world: dict[str, Path]
) -> None:
    _install(machine, "claude")
    rules = Path.home() / ".claude" / "rules"
    operator = rules / "operator.md"
    operator.write_text("OPERATOR RULE\n")
    disclose(doctrine_world["profiles"])
    _install(machine, "claude")
    assert operator.read_text() == "OPERATOR RULE\n"
    assert (rules / "python-files.md").is_file()
    assert not (rules / "credentials.md").exists()


@pytest.mark.feature("global-disclosure-install")
def test_disclosed_rule_refresh_keeps_only_current_path_rules(machine: Any, doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import native
    from scripts.targets import get_adapter

    disclose(doctrine_world["profiles"])
    _install(machine, "claude")
    source = doctrine_world["bundle"] / ".claude" / "rules" / "python-files.md"
    source.write_text(source.read_text().replace("PYTHON RULE MARKER", "REFRESHED PATH MARKER"))
    assert native.refresh(get_adapter("claude"))
    rules = Path.home() / ".claude" / "rules"
    assert "REFRESHED PATH MARKER" in (rules / "python-files.md").read_text()
    assert not (rules / "credentials.md").exists()
    assert "REFRESHED PATH MARKER" not in _persona("claude").read_text()


@pytest.mark.feature("global-disclosure-install")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("environment_on", [False, True])
@pytest.mark.parametrize("profile_value", [None, "on", "off", "mapping"])
def test_global_install_uses_the_compiler_switch(
    machine: Any,
    doctrine_world: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    environment_on: bool,
    profile_value: str | None,
) -> None:
    from hooks import config
    from scripts.profiles import doctrine

    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", environment_on)
    bundle = doctrine_world["bundle"]
    (bundle / "doctrine.yaml").write_text(
        "version: 1\ninstructions: COMPILER OPENING MARKER\nkernel:\n  install-floor: {text: COMPILER KERNEL MARKER}\n"
    )
    manifest = doctrine_world["profiles"] / "engineer" / "profile.yml"
    if profile_value == "mapping":
        manifest.write_text(manifest.read_text() + "disclosure: {start: [shared/security]}\n")
    elif profile_value is not None:
        manifest.write_text(manifest.read_text() + f"disclosure: {profile_value}\n")
    enabled = environment_on if profile_value in (None, "mapping") else profile_value == "on"
    _install(machine, target)
    persona = _persona(target)
    text = persona.read_text()
    assert ("COMPILER KERNEL MARKER" in text) is enabled
    if enabled:
        assert "INTRO MARKER" not in text
        assert "<!-- ci-manifesto -->" not in text
        assert "PACKAGE ROLE MARKER" in text
        persona.write_text(text + "\nOPERATOR TAIL\n")
        _install(machine, target)
        assert persona.read_text().endswith("\nOPERATOR TAIL\n")
        assert "COMPILER OPENING MARKER" in doctrine.record(persona.parent)["sidecar"]["instructions"]
        if target == "claude":
            rules = {path.name: path.read_text() for path in (persona.parent / "rules").glob("*.md")}
            assert "PYTHON RULE MARKER" in rules["python-files.md"]
            assert all("paths:" in rule for rule in rules.values())
            assert "PYTHON RULE MARKER" not in text
        else:
            assert len(persona.read_bytes()) < 32_768
            config_doc = tomllib.loads((persona.parent / "config.toml").read_text())
            assert "project_doc_max_bytes" not in config_doc


@pytest.mark.feature("global-disclosure-install")
def test_global_install_preserves_distinct_compiler_path_rule_ids(
    machine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from hooks import config
    from scripts.doctrine.compile import Compiled
    from scripts.profiles import render

    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", True)
    original = render.native_start
    prefix = "---\npaths:\n- '**/*.py'\n---\n\n"

    def colliding(dirs: list[tuple[str, Path]]) -> Compiled:
        start = original(dirs)
        assert start is not None
        return replace(
            start,
            path_rules={"rule/team-python": prefix + "FIRST RULE\n", "rule/team/python": prefix + "SECOND RULE\n"},
        )

    monkeypatch.setattr(render, "native_start", colliding)
    _install(machine, "claude")
    rules = [path.read_text() for path in (_persona("claude").parent / "rules").glob("*.md")]
    assert len(rules) == 2
    assert any("FIRST RULE" in text for text in rules)
    assert any("SECOND RULE" in text for text in rules)
