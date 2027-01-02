"""The shared FastMCP rule is told whole at the start of every home, once, whichever layers hold a copy."""

import json
from pathlib import Path
from typing import Any

import pytest

from hooks.doctrine import budget, layers, loader, slicer
from scripts.doctrine.compile import compile
from tests.test_profile_render import world as world

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
NAME = "agentihooks-toolbelt.md"
RULE = "rule/agentihooks-toolbelt"
HEADING = "# FastMCP — Four Components, One Way (HARD RULE)"
ROLES = sorted(path.name for path in (PACKAGE / "roles").iterdir() if (path / "CLAUDE.md").is_file())


def _body(rule: Path) -> str:
    return rule.read_text().split("---\n", 2)[2].strip()


def _roots(role: str, *later: Path) -> list[layers.Layer]:
    own = [layers.Layer("package", PACKAGE), *(layers.Layer(f"later-{root.name}", root) for root in later)]
    return [*own, layers.Layer(f"package:{role}", PACKAGE / "roles" / role)]


@pytest.mark.feature("shared-fastmcp-rule-once-per-home")
@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_home_of_the_package_alone_is_told_the_rule_once_at_its_start(role: str, harness: str) -> None:
    source = PACKAGE / "roles" / role / "CLAUDE.md"
    compiled = compile(loader.load(_roots(role)), [(role, source)], harness)
    assert compiled.kernel.count(_body(PACKAGE / "rules" / NAME)) == 1
    assert HEADING not in compiled.role
    assert budget.measure("kernel", compiled.kernel) is None
    assert "agentihooks-toolbelt" not in compiled.index.split()


@pytest.mark.feature("shared-fastmcp-rule-once-per-home")
def test_a_later_layer_with_the_same_rule_file_gives_one_copy_the_later_one(tmp_path: Path) -> None:
    later = tmp_path / "bundle"
    (later / "rules").mkdir(parents=True)
    (later / "rules" / NAME).write_text(f"---\ndescription: later\n---\n\n{HEADING}\n\nTHE LATER COPY\n")
    entry = {"path": f"rules/{NAME}", "heading": HEADING.removeprefix("# ")}
    (later / "doctrine.yaml").write_text(json.dumps({"version": 1, "kernel": {RULE: entry}}))
    role = PACKAGE / "roles" / "engineer" / "CLAUDE.md"
    compiled = compile(loader.load(_roots("engineer", later)), [("engineer", role)], "claude")
    assert compiled.kernel.count(HEADING) == 1
    assert "THE LATER COPY" in compiled.kernel
    assert "one of four components" not in compiled.kernel


@pytest.mark.feature("shared-fastmcp-rule-once-per-home")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_the_start_rules_left_the_rule_file_whole(harness: str) -> None:
    doctrine = loader.load(_roots("engineer"))
    held = {key: entry for key, entry in doctrine.rules.items() if key.startswith("rule.toolbelt.")}
    assert len(held) == 7
    for key, entry in held.items():
        assert entry.path is not None and entry.path.name == "start-rules.md", key
        section = slicer.passage(entry.path.read_text(), entry.heading)
        assert len(section.splitlines()) > 1, key
    compiled = compile(doctrine, [("engineer", PACKAGE / "roles" / "engineer" / "CLAUDE.md")], harness)
    assert [key for key, entry in held.items() if entry.level == "always" and entry.digest not in compiled.kernel] == []


@pytest.mark.feature("shared-fastmcp-rule-once-per-home")
@pytest.mark.parametrize("bundled", [False, True])
def test_a_rendered_home_holds_the_rule_once(world: dict[str, Any], bundled: bool) -> None:
    from scripts.profiles import render

    rules = world["bundle"] / ".claude" / "rules"
    if bundled:
        (rules / NAME).write_text(f"{HEADING}\n\nTHE LATER COPY\n")
        entry = {"path": f".claude/rules/{NAME}", "heading": HEADING.removeprefix("# ")}
        (world["bundle"] / "doctrine.yaml").write_text(json.dumps({"version": 1, "kernel": {RULE: entry}}))
    else:
        world["install"]._save_state({})
    home = render.render_claude("engineer")
    assert home is not None
    persona = (home / "CLAUDE.md").read_text()
    assert persona.splitlines().count(HEADING) == 1
    assert ("THE LATER COPY" in persona) is bundled
