from pathlib import Path
from shutil import copytree, ignore_patterns
from typing import Any

import pytest
import yaml

from hooks.doctrine import budget
from scripts.swarm import fresh_proof
from tests.test_bundle_rules_guard import loaded_bundle

CHECK = "shared-fastmcp-rule-once-per-home"
HEADING = "# FastMCP — Four Components, One Way (HARD RULE)"
PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
ROLES = sorted(path.name for path in (PACKAGE / "roles").iterdir() if (path / "CLAUDE.md").is_file())
OLD = [
    "doctrine_read",
    "doctrine_lookup",
    "doctrine_index",
    "doctrine_brief",
    "resource_list",
    "resource_read",
    "prompt_get",
    "agentihooks doctrine read",
    "agentihooks doctrine index",
    "agentihooks doctrine lookup",
    "mcp__agentihooks__doctrine_read",
]


@pytest.mark.feature("shared-fastmcp-rule-session-check")
def test_registered_check_renders_all_package_homes() -> None:
    assert CHECK in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("shared-fastmcp-rule-session-check")
@pytest.mark.parametrize("role", ROLES)
def test_registered_check_refuses_an_old_name_in_any_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, role: str
) -> None:
    from scripts.feature_checks import shared_fastmcp_rule

    package = copytree(PACKAGE, tmp_path / "package", ignore=ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    source = package / "roles" / role / "CLAUDE.md"
    source.write_text(f"{source.read_text()}\nresource_read\n")
    monkeypatch.setattr(shared_fastmcp_rule, "PACKAGE", package)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("shared-fastmcp-rule-session-check")
@pytest.mark.parametrize("fault", ["missing", "duplicate", *OLD])
def test_registered_check_refuses_damaged_start_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault: str
) -> None:
    from scripts.feature_checks import shared_fastmcp_rule

    package = copytree(PACKAGE, tmp_path / "package", ignore=ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    source = (
        package / "roles" / ROLES[-1] / "CLAUDE.md"
        if fault == "duplicate"
        else package / "rules" / "agentihooks-toolbelt.md"
    )
    text = source.read_text()
    if fault == "missing":
        text = text.replace(HEADING, "")
    else:
        text += f"\n{HEADING if fault == 'duplicate' else fault}\n"
    source.write_text(text)
    monkeypatch.setattr(shared_fastmcp_rule, "PACKAGE", package)
    assert not fresh_proof.CHECKS[CHECK]()


def _bundle_profile(root: Path, name: str, disclosure: str, text: str) -> None:
    folder = root / "profiles" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "profile.yml").write_text(f"name: {name}\n{disclosure}otel:\n  agent_class: {name}\n")
    (folder / "CLAUDE.md").write_text(text)


@pytest.mark.feature("shared-fastmcp-rule-session-check")
@pytest.mark.parametrize("name", ["finops", "access-agent"])
@pytest.mark.parametrize("fault", [HEADING, *OLD, "x" * budget.ROLE])
def test_registered_check_renders_each_bundle_profile_that_says_disclosure_on(
    tmp_path: Path, name: str, fault: str
) -> None:
    loaded_bundle(tmp_path)
    for profile in ("finops", "access-agent"):
        _bundle_profile(tmp_path, profile, "disclosure: on\n", "# Own text\n\nA short line.\n")
    assert fresh_proof.CHECKS[CHECK]()
    _bundle_profile(tmp_path, name, "disclosure: on\n", f"# Own text\n\n{fault}\n")
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("shared-fastmcp-rule-session-check")
@pytest.mark.parametrize("fault", [HEADING, *OLD, "x" * budget.ROLE])
def test_registered_check_renders_the_default_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault: str
) -> None:
    from scripts.targets._common import _install_module

    copytree(PACKAGE.parent / "default", tmp_path / "default", ignore=ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    monkeypatch.setattr(_install_module(), "PROFILES_DIR", tmp_path)
    assert fresh_proof.CHECKS[CHECK]()
    source = tmp_path / "default" / "CLAUDE.md"
    source.write_text(f"{source.read_text()}\n{fault}\n")
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("shared-fastmcp-rule-session-check")
@pytest.mark.parametrize("name", ["finops", "access-agent"])
def test_registered_check_refuses_a_finished_start_one_character_over_the_limit_of_the_renderer(
    tmp_path: Path, name: str
) -> None:
    from scripts.profiles import render

    def plant(filler: int) -> None:
        text = f"version: 1\nkernel:\n  filler: {{text: {'w' * filler}}}\n"
        (tmp_path / "profiles" / name / "doctrine.yaml").write_text(text)

    loaded_bundle(tmp_path)
    _bundle_profile(tmp_path, name, "disclosure: on\n", f"# Own text\n\n{'x' * (budget.ROLE - 200)}\n")
    plant(1)
    room = render.START_CEILING - len(render.persona(name, tmp_path / "scratch"))
    assert room > 0
    plant(1 + room)
    assert len(render.persona(name, tmp_path / "scratch")) == render.START_CEILING
    assert fresh_proof.CHECKS[CHECK]()
    plant(2 + room)
    with pytest.raises(ValueError, match=f"Profile {name} .*{render.START_CEILING}"):
        render.persona(name, tmp_path / "scratch")
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("shared-fastmcp-rule-session-check")
def test_registered_check_refuses_a_codex_start_of_a_switched_master_over_the_limit(tmp_path: Path) -> None:
    from scripts.profiles import codex_master, render

    def longest(filler: int) -> int:
        text = f"version: 1\nkernel:\n  filler: {{text: {'w' * filler}}}\n"
        (tmp_path / "profiles" / "master" / "doctrine.yaml").write_text(text)
        start = render.persona("master", tmp_path / "scratch")
        return max(len(codex_master.persona(start, push)) for push in (False, True))

    loaded_bundle(tmp_path)
    _bundle_profile(tmp_path, "master", "disclosure: on\n", f"# Own text\n\n{'x' * (budget.ROLE - 200)}\n")
    room = render.START_CEILING - longest(1)
    assert room > 0
    assert longest(1 + room) == render.START_CEILING
    assert fresh_proof.CHECKS[CHECK]()
    assert longest(2 + room) == render.START_CEILING + 1
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("shared-fastmcp-rule-session-check")
@pytest.mark.parametrize("role", ROLES)
def test_registered_check_refuses_a_package_role_start_one_character_over_the_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, role: str
) -> None:
    from hooks.doctrine import layers, loader
    from scripts.doctrine import compile as compiler
    from scripts.feature_checks import shared_fastmcp_rule
    from scripts.instruction_register import operator_rules
    from scripts.profiles import codex_master, compiled, render

    package = copytree(PACKAGE, tmp_path / "package", ignore=ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    folder = package / "roles" / role
    source, card = folder / "CLAUDE.md", folder / "doctrine.yaml"
    own: dict[str, Any] = yaml.safe_load(card.read_text()) if card.is_file() else {"version": 1}

    def home(filler: int) -> compiler.Compiled:
        kernel = {**own.get("kernel", {}), "filler": {"text": "w" * filler}}
        card.write_text(yaml.safe_dump({**own, "kernel": kernel}, sort_keys=False))
        roots = [layers.Layer("package", package), layers.Layer(f"package:{role}", folder)]
        return compiler.compile(loader.load(roots), [(role, source)], "claude")

    def longest(filler: int) -> int:
        whole = compiled.start_text(home(filler), (render.HEADER, render.FOOTER))
        start = render.finished(role, whole, operator_rules.Lapsed(), switched=True)
        codex = [codex_master.persona(start, push) for push in (False, True)] if role == "master" else []
        return max(map(len, [start, *codex]))

    source.write_text(f"{source.read_text()}\n{'x' * (budget.ROLE - len(home(1).role) - 100)}\n")
    monkeypatch.setattr(shared_fastmcp_rule, "PACKAGE", package)
    room = render.START_CEILING - longest(1)
    assert room > 0
    assert longest(1 + room) == render.START_CEILING
    assert fresh_proof.CHECKS[CHECK]()
    assert len(home(2 + room).kernel) <= budget.KERNEL
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("shared-fastmcp-rule-session-check")
@pytest.mark.parametrize("disclosure", ["", "disclosure: off\n", "disclosure:\n  start: [shared/security]\n"])
def test_registered_check_leaves_a_bundle_profile_without_the_switch_alone(tmp_path: Path, disclosure: str) -> None:
    loaded_bundle(tmp_path)
    _bundle_profile(tmp_path, "tax_runner", disclosure, f"{HEADING}\n")
    assert fresh_proof.CHECKS[CHECK]()
