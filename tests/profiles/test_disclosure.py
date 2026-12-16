"""A chain that declares disclosure starts with its floors and role, and keeps every other doc whole on demand."""

import json
import tomllib
from pathlib import Path

import pytest

from tests.profiles.doctrine_world import MANIFESTO, SHARED, disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.test_profile_render import _commit
from tests.test_profile_render import world as world

INLINE = (
    "SECURITY FLOOR MARKER",
    "STYLE MARKER",
    "FIVE MARKER",
    "CREDENTIAL MARKER",
    "PACKAGE ROLE MARKER",
    "BUNDLE ENGINEER MARKER",
    "ENGINEER ROLE RULE MARKER",
    "ENG BUNDLE RULE MARKER",
    "PYTHON RULE MARKER",
)
ON_DEMAND = (
    "BASELINE MARKER",
    "ICON MARKER",
    "FLEET MARKER",
    "INTRO MARKER",
    "TWO MARKER",
    "TWO ONE MARKER",
    "PACKAGE RULE MARKER",
    "\nBUNDLE RULE MARKER",
)
TWO_ONE = "## 2.1 Fast Lane\n\nTWO ONE MARKER\n\n### Sub\n\nSUB MARKER\n\n"


@pytest.fixture
def disclosed(doctrine_world: dict[str, Path]) -> Path:
    from scripts.profiles import render

    disclose(doctrine_world["profiles"])
    home = render.render_claude("engineer")
    assert home is not None
    return home


@pytest.mark.feature("profile-disclosure-start-persona")
def test_the_start_persona_holds_the_floors_the_role_and_the_index_only(disclosed: Path) -> None:
    from scripts.profiles import doctrine, render

    persona = (disclosed / "CLAUDE.md").read_text()

    assert all(marker in persona for marker in INLINE)
    assert not [marker for marker in ON_DEMAND if marker in persona]
    assert "# Doctrine on demand" in persona
    assert f"agentihooks doctrine read <id> --home {disclosed}" in persona
    assert "- shared/baseline — Baseline" in persona
    assert "- skill/pkg-skill — A package skill" in persona
    assert "/eng-skill" in persona and "/swarm-engineer" in persona
    assert render.binding.inspect(disclosed, "engineer", "claude")["canary"]
    assert persona.startswith(render.HEADER) and persona.endswith(f"\n\n{render.FOOTER}\n")
    assert len(persona) < 20_000
    assert doctrine.index(disclosed).startswith("# Doctrine on demand")


@pytest.mark.feature("profile-disclosure-start-persona")
def test_large_start_index_keeps_every_id_and_full_descriptions_remain_queryable(tmp_path: Path) -> None:
    from scripts.profiles import doctrine

    description = "Read the task and inspect its sources before assigning it to the next available engineer."
    rows = [(f"skill/engineering-tool-{number}", description) for number in range(140)]
    inline = doctrine.index_text(rows, tmp_path)
    detailed = doctrine.index_text(rows, tmp_path, commands=True)
    assert len(inline) < 7200
    assert all(f"- {doc_id} — Read the task" in inline for doc_id, _ in rows)
    assert all(f"{doc_id} — {description} — read: agentihooks doctrine read {doc_id}" in detailed for doc_id, _ in rows)


@pytest.mark.feature("profile-disclosure-start-persona")
def test_every_on_demand_doc_reads_back_byte_equal_to_its_source(disclosed: Path) -> None:
    from scripts.profiles import doctrine

    rows = doctrine.record(disclosed)["docs"]
    demand = [row["id"] for row in rows if row["place"] == "demand"]

    assert doctrine.read(disclosed, "shared") == SHARED
    assert doctrine.read(disclosed, "shared/baseline") == "## Baseline\n\nBASELINE MARKER\n\n"
    assert doctrine.read(disclosed, "rule/bundle-rule") == "BUNDLE RULE MARKER\n"
    assert doctrine.read(disclosed, "ANTON-CORE-CI-MANIFESTO") == MANIFESTO.split("---\n", 2)[2].lstrip("\n")
    assert "## not a heading" in doctrine.read(disclosed, "profile/dc-base/fleet")
    for doc_id in demand:
        group = next(row["group"] for row in rows if row["id"] == doc_id)
        assert doctrine.read(disclosed, doc_id) in doctrine.read(disclosed, group)
    assert "rule/pkg-rule" in demand and "skill/bundle-skill" in demand


@pytest.mark.feature("profile-disclosure-manifesto-sections")
@pytest.mark.parametrize("cited", ["ANTON-CORE-CI-MANIFESTO#2.1", "ci#2.1", "CI Manifesto §2.1", "anton-core-ci#2.1"])
def test_a_manifesto_section_reads_alone_by_id_alias_or_citation(disclosed: Path, cited: str) -> None:
    from scripts.profiles import doctrine

    assert doctrine.read(disclosed, cited) == TWO_ONE


@pytest.mark.feature("profile-disclosure-manifesto-sections")
def test_an_unknown_id_is_refused_with_the_nearest_ids(disclosed: Path) -> None:
    from scripts.profiles import doctrine

    with pytest.raises(doctrine.DoctrineError, match=r"unknown doctrine id ANTON-CORE-CI-MANIFESTO#9; nearest: ANTON"):
        doctrine.read(disclosed, "ANTON-CORE-CI-MANIFESTO#9")


@pytest.mark.feature("profile-disclosure-skills")
def test_only_front_door_skills_are_linked_and_the_rest_keep_their_scripts(disclosed: Path) -> None:
    from scripts.profiles import doctrine, render

    assert sorted(path.name for path in (disclosed / "skills").iterdir()) == ["eng-skill", "swarm-engineer"]
    kept = disclosed / "doctrine" / "skills"
    assert sorted(path.name for path in kept.iterdir()) == ["bundle-skill", "pkg-skill"]
    assert (kept / "pkg-skill" / "scripts" / "run.sh").is_file()
    assert not (kept / "pkg-skill").is_symlink()
    assert doctrine.read(disclosed, "skill/pkg-skill").startswith("---\nname: pkg-skill")
    assert doctrine.read(disclosed, "skill/eng-skill") == "---\nname: eng-skill\n---\n"
    recorded = json.loads((disclosed / render.binding.FILE).read_text())
    assert recorded["skills"] == ["eng-skill", "swarm-engineer"]


@pytest.mark.feature("profile-disclosure-start-persona")
def test_a_disclosed_home_stays_fresh_until_its_doctrine_is_gone(disclosed: Path) -> None:
    import shutil

    from scripts.profiles import render

    assert render.render_claude("engineer") is None
    shutil.rmtree(disclosed / "doctrine")
    assert render.render_claude("engineer") is not None


@pytest.mark.feature("profile-disclosure-start-persona")
def test_codex_reads_the_same_persona_and_doctrine_without_a_raised_ceiling(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import doctrine, render

    disclose(doctrine_world["profiles"])
    out = render.render_codex("engineer")
    assert out is not None

    assert (out / "AGENTS.md").read_text() == (out.parent / "claude" / "CLAUDE.md").read_text()
    assert doctrine.read(out, "ci#2.1") == TWO_ONE
    assert sorted(path.name for path in (out / "skills").iterdir()) == ["eng-skill", "swarm-engineer"]
    assert "project_doc_max_bytes" not in tomllib.loads((out / "config.toml").read_text())
    assert render.render_codex("engineer") is None
    (out / "doctrine").unlink()
    assert render.render_codex("engineer") is not None


@pytest.mark.feature("profile-disclosure-start-persona")
def test_copilot_keeps_the_same_doctrine_and_repairs_its_link(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import doctrine, render

    disclose(doctrine_world["profiles"])
    out = render.render_copilot("engineer")
    assert out is not None
    assert doctrine.read(out, "ci#2.1") == TWO_ONE
    assert render.render_copilot("engineer") is None
    (out / "doctrine").unlink()
    assert render.render_copilot("engineer") is not None


@pytest.mark.feature("profile-disclosure-start-persona")
def test_codex_raises_the_ceiling_for_a_large_utf8_persona(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import render

    (doctrine_world["profiles"] / "engineer" / "CLAUDE.md").write_text("界" * 12_000)
    disclose(doctrine_world["profiles"])
    out = render.render_codex("engineer")
    assert out is not None
    size = len((out / "AGENTS.md").read_bytes())
    assert 32_768 < size <= tomllib.loads((out / "config.toml").read_text())["project_doc_max_bytes"]


@pytest.mark.feature("profile-disclosure-skills")
def test_codex_does_not_restore_deferred_skills_or_commands(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import doctrine, render
    from tests.test_profile_render import _write

    bundle = doctrine_world["bundle"]
    native = bundle / ".codex" / "skills" / "native"
    replacement = bundle / "plugin" / "replacement"
    _write(native / "SKILL.md", "# Native\n")
    _write(replacement / "SKILL.md", "# Replacement\n")
    _write(bundle / ".claude" / "commands" / "extra.md", "---\ndescription: Extra\n---\n")
    monkeypatch.setattr(render.plugins, "plugin_skills", lambda *_: {"replacement": replacement})
    disclose(doctrine_world["profiles"])
    out = render.render_codex("engineer")
    assert out is not None
    assert sorted(path.name for path in (out / "skills").iterdir()) == ["eng-skill", "swarm-engineer"]
    assert json.loads((out / render.binding.FILE).read_text())["skills"] == ["eng-skill", "swarm-engineer"]
    assert doctrine.read(out, "skill/native") == "# Native\n"
    assert doctrine.read(out, "skill/replacement") == "# Replacement\n"
    assert "/extra" in (out / "AGENTS.md").read_text()


@pytest.mark.feature("profile-disclosure-validation")
@pytest.mark.parametrize(
    ("key", "refusal"),
    [
        ("disclosure:\n  begin: [shared/security]\n", "profile dc-base: disclosure key begin is unknown"),
        ("disclosure:\n  start: shared/security\n", "profile dc-base: disclosure.start must be a list of names"),
        ("disclosure: null\n", "profile dc-base: disclosure must be a mapping"),
        ("disclosure:\n  skills: false\n", "profile dc-base: disclosure.skills must be a list of names"),
        ("disclosure:\n  start: [shared/securty]\n", "unknown doctrine id shared/securty; nearest: shared/security"),
        ("disclosure:\n  skills: [pkg-skil]\n", "unknown front door skill pkg-skil; nearest: pkg-skill"),
    ],
)
def test_a_bad_disclosure_key_refuses_the_render_naming_it(
    doctrine_world: dict[str, Path], key: str, refusal: str
) -> None:
    from scripts.profiles import render

    manifest = doctrine_world["profiles"] / "dc-base" / "profile.yml"
    manifest.write_text(manifest.read_text() + key)
    _commit(doctrine_world["bundle"], "bad key")

    with pytest.raises(ValueError, match=refusal):
        render.render_claude("engineer")
