"""The package's FastMCP manifesto, its build skill, its doctrine sidecar and the templates the sidecar carries."""

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from hooks import config
from hooks.context import profile_chain
from scripts import ci_changelog_fragments, pr_body
from scripts.handoff import check as handoff
from scripts.profiles import manifestos, sidecar
from scripts.swarm_ledger import new_ledger
from tests.test_package_swarm_skills import test_swarm_skills_pass_the_skill_gate as skill_gate
from tests.test_profile_render import world as world

pytestmark = pytest.mark.unit

PACKAGE = sidecar.PACKAGE
TEMPLATES = PACKAGE / "templates"
SKILL = PACKAGE / "skills" / "fastmcp-build"
ASSETS = {
    "skill/fastmcp-build": [
        "skills/fastmcp-build/templates/server.py",
        "skills/fastmcp-build/references/composition_root.py",
        "skills/fastmcp-build/references/provider.py",
        "skills/fastmcp-build/references/connector.py",
    ],
    "skill/handoff": ["templates/handoff.md"],
    "skill/swarm-ledger": ["templates/ledger-content.json"],
    "rule/delivery-tiers": ["templates/changelog.md", "templates/pull-request.md"],
}


@pytest.fixture
def package(world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The shipped package with no bundle linked, every role of it starting with the rule the kernel holds."""
    copy = tmp_path / "shipped"
    shutil.copytree(PACKAGE, copy, ignore=shutil.ignore_patterns("__pycache__"))
    for role in manifestos.roles():
        manifest = copy / "roles" / role / "profile.yml"
        manifest.write_text(manifest.read_text().rstrip("\n") + "\ndisclosure:\n  start: [rule/agentihooks-toolbelt]\n")
    monkeypatch.setattr(world["install"], "PACKAGE_FEATURES_DIR", copy)
    monkeypatch.setattr(profile_chain, "PACKAGE_ROLES", copy / "roles")
    monkeypatch.setattr(config, "PACKAGE_MANIFESTOS", copy / "manifestos")
    world["install"]._save_state({})
    return copy


def _render(role: str) -> Path:
    from scripts.profiles import render

    home = render.render_claude(role)
    assert home is not None
    return home


@pytest.mark.parametrize("role", manifestos.roles())
@pytest.mark.feature("package-fastmcp-doctrine")
def test_every_disclosed_package_role_carries_the_sidecar_and_passes_the_check(
    package: Path, capsys: pytest.CaptureFixture[str], role: str
) -> None:
    from scripts.doctrine import cli
    from scripts.profiles import doctrine

    home = _render(role)

    found = doctrine.record(home)
    sections = found["sidecar"]["sections"]
    assert {key: sorted(row["assets"]) for key, row in sections.items() if row["assets"]} == {
        key: sorted(names) for key, names in ASSETS.items()
    }
    for row in sections.values():
        for name, copied in row["assets"].items():
            assert (home / copied).read_bytes() == (package / name).read_bytes()
    assert "# Doctrine triggers" in (home / "CLAUDE.md").read_text()
    held = {row["group"] for row in found["docs"]}
    assert "FASTMCP-MANIFESTO" in held
    capsys.readouterr()
    code = cli.main(["check", "--home", str(home)])
    out = capsys.readouterr().out
    faults = [line for line in out.splitlines() if line.startswith("FAULT")]
    assert code == bool(faults)
    assert [line for line in faults if not re.match(r"FAULT: the (?:kernel|role) output holds", line)] == []
    assert not re.search(r"^(?:digest|instructions|opening) .*over budget", out, re.M)


@pytest.mark.parametrize("asset", sorted(name for names in ASSETS.values() for name in names))
@pytest.mark.feature("package-fastmcp-doctrine")
def test_a_package_that_lost_an_asset_is_refused(package: Path, asset: str) -> None:
    (package / asset).unlink()

    with pytest.raises(ValueError, match=f"missing asset {re.escape(asset)}"):
        _render("engineer")


@pytest.mark.feature("package-fastmcp-doctrine")
def test_an_engineer_reads_a_section_by_its_citation(package: Path) -> None:
    from scripts.profiles import doctrine

    text = doctrine.read(_render("engineer"), "FastMCP Manifesto §3")

    assert text.startswith("## 3. Providers and transforms")


@pytest.mark.feature("package-fastmcp-doctrine")
def test_the_skill_passes_the_skill_gate_and_every_reference_is_linked() -> None:
    skill_gate(SKILL.name)
    text = (SKILL / "SKILL.md").read_text()
    kept = [path for folder in ("references", "templates") for path in (SKILL / folder).iterdir() if path.is_file()]

    assert {str(path.relative_to(SKILL)) for path in kept} == set(re.findall(r"\]\(([^)]+)\)", text))
    assert not re.search(r"manifesto|§|~/\.claude/skills", "".join(path.read_text() for path in kept), re.I)


@pytest.mark.feature("package-fastmcp-doctrine")
def test_the_handoff_template_passes_the_handoff_check() -> None:
    assert handoff.problems((TEMPLATES / "handoff.md").read_text(), lambda address: True) == []


@pytest.mark.feature("package-fastmcp-doctrine")
def test_the_pull_request_template_asks_for_every_section_and_passes_once_filled() -> None:
    text = (TEMPLATES / "pull-request.md").read_text()

    assert pr_body.missing_sections(text) == list(pr_body.SECTIONS)
    assert pr_body.missing_sections(re.sub(r"<!--.*?-->", "Filled.", text, flags=re.S)) == []


@pytest.mark.feature("package-fastmcp-doctrine")
def test_the_changelog_template_opens_with_a_section_the_release_notes_read() -> None:
    assert ci_changelog_fragments.heading_problems((TEMPLATES / "changelog.md").read_text()) == []


@pytest.mark.feature("package-fastmcp-doctrine")
def test_the_ledger_template_builds_a_ledger_whose_task_is_build_ready() -> None:
    content = json.loads((TEMPLATES / "ledger-content.json").read_text())

    assert new_ledger.check(content) == []
    document = new_ledger.build_doc(content)
    assert document["tasks"][0]["phase"] == document["phases"][0]["id"]
    described = document["tasks"][0]["description"]
    assert len(described.split()) >= 40
    assert all(f"{word}:" in described for word in ("Seam", "Territory", "Tests", "Proof"))
