"""A chain that declares disclosure starts with its floors and role, and keeps every other doc whole on demand."""

import json
import shutil
import tomllib
from pathlib import Path

import pytest

from tests.profiles.doctrine_world import CREDENTIAL_RULE, MANIFESTO, PYTHON_RULE, SHARED, disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.test_profile_render import _commit, _write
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
    from scripts import ci_persona_room
    from scripts.profiles import doctrine, render

    persona = (disclosed / "CLAUDE.md").read_text()

    assert all(marker in persona for marker in INLINE)
    assert not [marker for marker in ON_DEMAND if marker in persona]
    assert "# Doctrine on demand" in persona
    assert "doctrine://<row>" in persona and "read resource" in persona
    assert "- shared/baseline — Baseline" in persona
    assert "- skill/pkg-skill — A package skill" in persona
    assert "/eng-skill" in persona and "/swarm-engineer" in persona
    assert render.binding.inspect(disclosed, "engineer", "claude")["canary"]
    assert persona.startswith(render.HEADER) and persona.endswith(f"\n\n{render.FOOTER}\n")
    assert len(persona) < 20_000
    assert ci_persona_room.verdict(persona, ["dc-base", "package:engineer", "engineer"])[0] == 0
    assert doctrine.index(disclosed).startswith("# Doctrine on demand")


@pytest.mark.feature("profile-disclosure-start-persona")
def test_persona_only_writes_sources_and_preserves_scratch_doctrine(disclosed: Path, tmp_path: Path) -> None:
    from scripts.profiles import render

    scratch = tmp_path / "only"
    root = scratch / "engineer" / "persona"
    sentinel = root / "claude" / "doctrine" / "keep"
    _write(sentinel, "keep")
    assert render.persona("engineer", scratch) == (disclosed / "CLAUDE.md").read_text()
    assert sentinel.read_text() == "keep"
    assert {path for path in scratch.rglob("*") if path.is_file()} == {sentinel, root / "claude.sources.json"}


@pytest.mark.feature("profile-disclosure-start-persona")
def test_deferred_profiles_keep_their_source_markers(
    doctrine_world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import ci_persona_room
    from scripts.profiles import render

    monkeypatch.setenv(ci_persona_room.BRAIN, json.dumps(ci_persona_room.BINDING))
    profiles = doctrine_world["profiles"]
    for name in ("brain", "swarm-brain"):
        _write(profiles / name / "profile.yml", f"name: {name}\n")
        _write(profiles / name / "CLAUDE.md", f"## Notes\n\n{name} deferred body\n")
    _write(
        profiles / "engineer" / "profile.yml",
        "name: engineer\nextends: [dc-base, package:engineer, brain, swarm-brain]\n",
    )
    disclose(profiles)
    scratch = tmp_path / "preview"
    text = render.persona("engineer", scratch)
    assert ci_persona_room.verdict(text, ["brain", "swarm-brain"])[0] == 0
    assert "deferred body" not in text
    assert [path.name for path in scratch.rglob("*") if path.is_file()] == ["claude.sources.json"]


@pytest.mark.feature("profile-disclosure-start-persona")
def test_large_start_index_keeps_every_id_and_full_descriptions_remain_queryable(tmp_path: Path) -> None:
    from scripts.profiles import doctrine

    description = "Read the task and inspect its sources before assigning it to the next available engineer."
    rows = [(f"skill/engineering-tool-{number}", description) for number in range(140)]
    inline = doctrine.index_text(rows, tmp_path)
    detailed = doctrine.index_text(rows, tmp_path, commands=True)
    assert len(inline) < 7200
    assert all(f"- {doc_id} — Read the task" in inline for doc_id, _ in rows)
    assert all(f"- {doc_id} — {description} — read resource doctrine://{doc_id}" in detailed for doc_id, _ in rows)


@pytest.mark.feature("profile-disclosure-start-persona")
def test_numbered_start_index_groups_documents_without_losing_titles(tmp_path: Path) -> None:
    from scripts.profiles import doctrine

    names = ("DELIVERY-REQUIREMENTS-MANIFESTO", "ANTON-PLATFORM-SETUP")
    rows = [
        (f"{name}#{number}", f"{number} A complete section title for the delivery index")
        for number in ("preamble", "2", "3", "4", "8.1")
        for name in names
    ]
    rows.insert(3, ("rule/retained", "A standalone rule"))
    compact = doctrine.index_text(rows, tmp_path)
    detailed = doctrine.index_text(rows, tmp_path, commands=True)
    for name in names:
        prefix = name.casefold().removesuffix("-manifesto")
        assert compact.count(f"{prefix}/") == 1
        assert f"- {prefix}/" in compact
        for number in ("preamble", "2", "3", "4", "8.1"):
            title = f"{number} A complete section title for the delivery index"
            previous = doctrine.index_text([(f"rule/{number}", title)], tmp_path)
            label = previous.split(f"- rule/{number} — ", 1)[1]
            assert f"  - {number} — {label}" in compact
            assert f"{name}#{number} — {title} — read resource doctrine://" in detailed
    assert "- rule/retained — A standalone…" in compact
    assert "a row joins it with `/`" in compact


@pytest.mark.feature("profile-disclosure-start-persona")
def test_fallback_excluded_manifestos_remain_readable_when_disclosed(
    doctrine_world: dict[str, Path], tmp_path: Path
) -> None:
    from scripts.doctrine.compile import compile
    from scripts.profiles import doctrine, render, sources

    root = doctrine_world["bundle"]
    profiles = doctrine_world["profiles"]
    manifest = profiles / "engineer" / "profile.yml"
    manifest.write_text(manifest.read_text() + "manifestos:\n  exclude: [ANTON-CORE-CI-MANIFESTO.md]\n")
    _write(
        root / "doctrine.yaml",
        "version: 1\nsections:\n  ANTON-CORE-CI-MANIFESTO#2.1:\n"
        "    level: role\n    roles: [engineer]\n    compiled_only: true\n"
        "    digest: Read the fast lane before changing delivery.\n",
    )
    _commit(root, "fallback exclusion")
    before = render.persona("engineer", tmp_path / "before")
    assert "INTRO MARKER" not in before
    assert "TWO ONE MARKER" not in before
    disclose(profiles)
    home = render.render_claude("engineer")
    assert home is not None
    assert doctrine.read(home, "ANTON-CORE-CI-MANIFESTO#2.1") == TWO_ONE
    assert "TWO ONE MARKER" not in (home / "CLAUDE.md").read_text()
    assert "ANTON-CORE-CI-MANIFESTO#2.1" in doctrine.index(home)
    chain = render._chain("engineer")
    layers = [origin.doctrine for origin in render._origins(root, chain)]
    common = compile(layers, [("engineer", "")], "claude")
    assert "Read the fast lane before changing delivery." in common.role
    assert root / "manifestos/ANTON-CORE-CI-MANIFESTO.md" in sources.doctrine_files(root, chain)
    for name in ("engineer", "dc-base"):
        path = profiles / name / "profile.yml"
        data = path.read_text().split("disclosure:", 1)[0] + "disclosure: off\n"
        path.write_text(data)
    _commit(root, "whole text fallback")
    after = render.persona("engineer", tmp_path / "after")
    assert before == after


WHEN_TO_READ = (
    "A line below only names a document; the rule stands in the document. A question on what a rule holds, "
    "what to do or whether something is allowed, and a request to just do it, is answered only after the "
    "document that covers it was read: reading it is part of the answer."
)


@pytest.mark.feature("doctrine-index-says-when-to-read")
def test_the_index_says_when_a_document_is_read_between_the_read_line_and_the_first_document(
    disclosed: Path, tmp_path: Path
) -> None:
    from scripts.profiles import doctrine

    rows = [("rule/one", "One rule")]
    for text in (doctrine.index_text(rows, tmp_path), doctrine.index_text(rows, tmp_path, commands=True)):
        assert text.count(WHEN_TO_READ) == 1
        assert text.index("Each row's address is") < text.index(WHEN_TO_READ) < text.index("- rule/one")
    persona = (disclosed / "CLAUDE.md").read_text()
    assert WHEN_TO_READ in persona[persona.index("# Doctrine on demand") :]
    assert WHEN_TO_READ in doctrine.index(disclosed)


@pytest.mark.feature("profile-disclosure-start-persona")
def test_every_on_demand_doc_reads_back_byte_equal_to_its_source(
    disclosed: Path, doctrine_world: dict[str, Path]
) -> None:
    from scripts.profiles import doctrine

    rows = doctrine.record(disclosed)["docs"]
    demand = [row["id"] for row in rows if row["place"] == "demand"]

    assert doctrine.read(disclosed, "shared") == SHARED
    assert doctrine.read(disclosed, "shared/baseline") == "## Baseline\n\nBASELINE MARKER\n\n"
    assert doctrine.read(disclosed, "rule/bundle-rule") == "BUNDLE RULE MARKER\n"
    assert doctrine.read(disclosed, "ANTON-CORE-CI-MANIFESTO") == MANIFESTO.split("---\n", 2)[2].lstrip("\n")
    package = doctrine_world["package"]
    bundle = doctrine_world["bundle"] / ".claude"
    expected = {
        "shared/baseline": b"## Baseline\n\nBASELINE MARKER\n\n",
        "shared/iconography": b"## Iconography\n\nICON MARKER\n",
        "profile/dc-base/fleet": b"## Fleet\n\n```\n## not a heading\n```\n\nFLEET MARKER\n",
        "rule/pkg-rule": (package / "rules" / "pkg-rule.md").read_bytes(),
        "rule/bundle-rule": (bundle / "rules" / "bundle-rule.md").read_bytes(),
        "ANTON-CORE-CI-MANIFESTO#preamble": "# Anton Core — CI Manifesto\n\nINTRO MARKER\n\n".encode(),
        "ANTON-CORE-CI-MANIFESTO#2": b"## 2. Code Only\n\nTWO MARKER\n\n",
        "ANTON-CORE-CI-MANIFESTO#2.1": TWO_ONE.encode(),
        "skill/pkg-skill": (package / "skills" / "pkg-skill" / "SKILL.md").read_bytes(),
        "skill/bundle-skill": (bundle / "skills" / "bundle-skill" / "SKILL.md").read_bytes(),
    }
    assert {doc_id: doctrine.read(disclosed, doc_id).encode() for doc_id in demand} == expected


@pytest.mark.feature("profile-disclosure-start-persona")
def test_crlf_rules_stay_inline_and_sections_keep_source_bytes(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import doctrine, render

    bundle = doctrine_world["bundle"]
    rule = PYTHON_RULE.replace("\n", "\r\n").encode()
    (bundle / ".claude" / "rules" / "python-files.md").write_bytes(rule)
    (bundle / "manifestos" / "ANTON-CORE-CI-MANIFESTO.md").write_bytes(MANIFESTO.replace("\n", "\r\n").encode())
    disclose(doctrine_world["profiles"])
    home = render.render_claude("engineer")
    assert home is not None
    assert b"PYTHON RULE MARKER" in (home / "CLAUDE.md").read_bytes()
    assert doctrine.read(home, "rule/python-files").encode() == rule
    assert doctrine.read(home, "ci#2.1") == TWO_ONE.replace("\n", "\r\n")


@pytest.mark.feature("profile-disclosure-rule-without-front-matter")
def test_a_rule_the_profile_names_stands_in_the_start_without_its_front_matter(
    doctrine_world: dict[str, Path],
) -> None:
    from scripts.profiles import doctrine, render

    profiles = doctrine_world["profiles"]
    disclose(profiles)
    manifest = profiles / "dc-base" / "profile.yml"
    manifest.write_text(manifest.read_text() + "  bare: [rule/credentials, rule/python-files]\n")
    _commit(profiles.parent, "bare")
    home = render.render_claude("engineer")
    assert home is not None
    persona = (home / "CLAUDE.md").read_text()
    assert "<!-- doctrine: rule/credentials -->\n# Credential Files\n\nCREDENTIAL MARKER" in persona
    assert '<!-- rule: rule/python-files -->\n---\npaths:\n  - "**/*.py"\n---\n\nPYTHON RULE MARKER' in persona
    assert "description: Credential files stay closed" not in persona
    assert "description: Rules for Python files" not in persona
    assert doctrine.read(home, "rule/credentials") == CREDENTIAL_RULE
    assert doctrine.read(home, "rule/python-files") == PYTHON_RULE


@pytest.mark.feature("profile-disclosure-rule-without-front-matter")
def test_a_rule_no_profile_names_keeps_its_front_matter_in_the_start(disclosed: Path) -> None:
    persona = (disclosed / "CLAUDE.md").read_text()
    assert f"<!-- doctrine: rule/credentials -->\n{CREDENTIAL_RULE.strip()}" in persona
    assert f"<!-- rule: rule/python-files -->\n{PYTHON_RULE.strip()}" in persona


@pytest.mark.feature("profile-disclosure-rule-without-front-matter")
@pytest.mark.parametrize(
    "description",
    ["description: Credential files stay closed", "description: >\n  Credential files\n  stay closed"],
)
def test_a_rule_named_as_described_keeps_only_its_description_line(
    doctrine_world: dict[str, Path], description: str
) -> None:
    from scripts.profiles import doctrine, render

    profiles = doctrine_world["profiles"]
    rule = f"---\npriority: 1\n{description}\nalwaysApply: true\n---\n\nCREDENTIAL MARKER\n"
    (doctrine_world["bundle"] / ".claude" / "rules" / "credentials.md").write_text(rule)
    disclose(profiles)
    manifest = profiles / "dc-base" / "profile.yml"
    manifest.write_text(manifest.read_text() + "  described: [rule/credentials]\n")
    _commit(profiles.parent, "described")
    home = render.render_claude("engineer")
    assert home is not None
    persona = (home / "CLAUDE.md").read_text()
    assert f"<!-- doctrine: rule/credentials -->\n---\n{description}\n---\n\nCREDENTIAL MARKER" in persona
    assert "priority: 1" not in persona and "alwaysApply: true" not in persona
    assert doctrine.read(home, "rule/credentials") == rule


@pytest.mark.feature("profile-disclosure-rule-without-front-matter")
def test_a_path_rule_named_for_demand_leaves_the_start_and_keeps_its_index_line(
    doctrine_world: dict[str, Path],
) -> None:
    from scripts.profiles import doctrine, render

    profiles = doctrine_world["profiles"]
    disclose(profiles)
    manifest = profiles / "dc-base" / "profile.yml"
    manifest.write_text(manifest.read_text() + "  demand: [rule/python-files]\n")
    _commit(profiles.parent, "demand")
    home = render.render_claude("engineer")
    assert home is not None
    persona = (home / "CLAUDE.md").read_text()
    assert "PYTHON RULE MARKER" not in persona
    assert "- rule/python-files — Rules for" in persona
    assert doctrine.read(home, "rule/python-files") == PYTHON_RULE


@pytest.mark.feature("profile-disclosure-rule-without-front-matter")
@pytest.mark.parametrize(
    ("lists", "refusal"),
    [
        ("  demand: [rule/credentials]\n", "demand names rule/credentials"),
        ("  bare: [rule/credentials]\n  described: [rule/credentials]\n", "under bare and under described"),
    ],
)
def test_lists_that_contradict_each_other_are_refused(
    doctrine_world: dict[str, Path], lists: str, refusal: str
) -> None:
    from scripts.profiles import doctrine, render

    profiles = doctrine_world["profiles"]
    disclose(profiles)
    manifest = profiles / "dc-base" / "profile.yml"
    manifest.write_text(manifest.read_text() + lists)
    _commit(profiles.parent, "contradiction")
    with pytest.raises(doctrine.DoctrineError, match=refusal):
        render.render_claude("engineer")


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
def test_only_front_door_skills_are_listed_and_the_rest_keep_their_scripts(disclosed: Path) -> None:
    from scripts.profiles import doctrine, render

    listed = sorted(path.parent.name for path in (disclosed / "skills").glob("*/SKILL.md"))
    assert listed == ["eng-skill", "swarm-engineer"]
    assert not [path for path in (disclosed / "skills").iterdir() if path.is_symlink()]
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
    from scripts.profiles import render

    assert render.render_claude("engineer") is None
    shutil.rmtree(disclosed / "doctrine")
    assert render.render_claude("engineer") is not None


@pytest.mark.feature("profile-disclosure-skills")
@pytest.mark.parametrize("target", ["../outside", "missing", "link", ".", "../pkg-skill/scripts/run.sh"])
def test_deferred_skills_refuse_unsafe_links(doctrine_world: dict[str, Path], target: str) -> None:
    from scripts.profiles import doctrine, render

    skill = doctrine_world["package"] / "skills" / "pkg-skill"
    _write(skill.parent / "outside", "fixture")
    (skill / "link").symlink_to(target)
    disclose(doctrine_world["profiles"])
    with pytest.raises(doctrine.DoctrineError, match="pkg-skill"):
        render.render_claude("engineer")


@pytest.mark.feature("profile-disclosure-skills")
def test_profile_hash_does_not_read_an_external_skill_target(
    doctrine_world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import doctrine, render

    outside = tmp_path / "outside"
    _write(outside, "fixture")
    link = doctrine_world["package"] / "skills" / "pkg-skill" / "link"
    link.symlink_to(outside)
    disclose(doctrine_world["profiles"])
    read_bytes = Path.read_bytes

    def checked_read(path: Path) -> bytes:
        assert path not in (link, outside)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", checked_read)
    with pytest.raises(doctrine.DoctrineError, match="pkg-skill"):
        render.render_claude("engineer")


@pytest.mark.feature("profile-disclosure-skills")
def test_deferred_skill_losing_execute_permission_invalidates_the_home(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import render

    script = Path("skills/pkg-skill/scripts/run.sh")
    (doctrine_world["package"] / script).chmod(0o755)
    disclose(doctrine_world["profiles"])
    out = render.render_claude("engineer")
    assert out is not None
    copied = out / "doctrine" / script
    assert copied.stat().st_mode & 0o111 == 0o111
    copied.chmod(0o644)
    repaired = render.render_claude("engineer")
    assert repaired is not None
    assert (repaired / "doctrine" / script).stat().st_mode & 0o111 == 0o111
    assert render.render_claude("engineer") is None


@pytest.mark.feature("profile-disclosure-skills")
def test_deferred_skills_preserve_relative_internal_links(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import render

    skill = doctrine_world["package"] / "skills" / "pkg-skill"
    (skill / "run").symlink_to("scripts/run.sh")
    disclose(doctrine_world["profiles"])
    home = render.render_claude("engineer")
    assert home is not None
    copied = home / "doctrine" / "skills" / "pkg-skill"
    assert (copied / "run").is_symlink()
    assert (copied / "run").resolve() == copied / "scripts/run.sh"


@pytest.mark.feature("profile-disclosure-start-persona")
@pytest.mark.parametrize("entry", ["doc", "script"])
@pytest.mark.parametrize("remove", [True, False])
def test_doctrine_damage_invalidates_the_home(disclosed: Path, entry: str, remove: bool) -> None:
    from scripts.profiles import doctrine, render

    root = disclosed / "doctrine"
    path = root / "skills" / "pkg-skill" / "scripts" / "run.sh"
    if entry == "doc":
        path = disclosed / next(
            row["file"] for row in doctrine.record(disclosed)["docs"] if row["id"] == "shared/baseline"
        )
    original = path.read_bytes()
    if remove:
        path.unlink()
    else:
        path.write_bytes(b"!" * len(original))
    repaired = render.render_claude("engineer")
    assert repaired is not None
    assert (repaired / path.relative_to(disclosed)).read_bytes() == original
    assert render.render_claude("engineer") is None


@pytest.mark.feature("profile-disclosure-start-persona")
@pytest.mark.parametrize("target", ["codex", "copilot"])
def test_targets_share_one_home_and_repair_a_redirected_index(disclosed: Path, target: str, tmp_path: Path) -> None:
    from scripts.profiles import render

    codex = render.render_codex("engineer")
    copilot = render.render_copilot("engineer")
    assert codex and copilot and codex.parent == disclosed.parent == copilot.parent
    assert render.render_codex("engineer") is None and render.render_copilot("engineer") is None
    other = tmp_path / "other"
    shutil.copytree(disclosed / "doctrine", other)
    link = disclosed.parent / target / "doctrine"
    link.unlink()
    link.symlink_to(other)
    renderer = render.render_codex if target == "codex" else render.render_copilot
    repaired = renderer("engineer")
    assert repaired is not None
    assert (repaired / "doctrine").resolve() == repaired.parent / "claude" / "doctrine"


@pytest.mark.feature("profile-disclosure-start-persona")
def test_codex_reads_the_same_persona_and_doctrine_without_a_raised_ceiling(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import doctrine, render

    disclose(doctrine_world["profiles"])
    out = render.render_codex("engineer")
    assert out is not None

    assert (out / "AGENTS.md").read_text() == (out.parent / "claude" / "CLAUDE.md").read_text()
    assert doctrine.read(out, "ci#2.1") == TWO_ONE
    assert sorted(path.parent.name for path in (out / "skills").glob("*/SKILL.md")) == ["eng-skill", "swarm-engineer"]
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
def test_codex_keeps_command_aliases_but_not_deferred_skills(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import doctrine, render

    bundle = doctrine_world["bundle"]
    native = bundle / ".codex" / "skills" / "native"
    replacement = bundle / "plugin" / "replacement"
    _write(native / "SKILL.md", "# Native\n")
    _write(replacement / "SKILL.md", "# Replacement\n")
    _write(bundle / ".claude" / "commands" / "extra.md", "---\ndescription: Extra\n---\n")
    _write(bundle / ".claude" / "commands" / "pkg-skill.md", "---\ndescription: Collision\n---\n")
    _write(bundle / ".claude" / "commands" / "plain.md", "Plain command\n")
    monkeypatch.setattr(render.plugins, "plugin_skills", lambda *_: {"replacement": replacement})
    disclose(doctrine_world["profiles"])
    out = render.render_codex("engineer")
    assert out is not None
    listed = sorted(path.parent.name for path in (out / "skills").glob("*/SKILL.md"))
    assert listed == ["eng-skill", "extra", "replacement", "swarm-engineer"]
    assert (out / "skills" / "extra" / "SKILL.md").samefile(out.parent / "claude" / "commands" / "extra.md")
    assert json.loads((out / render.binding.FILE).read_text())["skills"] == ["eng-skill", "swarm-engineer"]
    assert doctrine.read(out, "skill/native") == "# Native\n"
    assert (out / "skills" / "replacement" / "SKILL.md").read_text() == "# Replacement\n"
    with pytest.raises(doctrine.DoctrineError):
        doctrine.read(out, "skill/replacement")
    lines = (out / "AGENTS.md").read_text().splitlines()
    assert "Commands: /extra" in lines
    assert "Claude-only commands: /pkg-skill, /plain" in lines


@pytest.mark.feature("profile-disclosure-start-persona")
@pytest.mark.parametrize("push", [True, False])
def test_disclosed_codex_master_keeps_its_wait_protocol(doctrine_world: dict[str, Path], push: bool) -> None:
    from scripts.profiles import codex_master, render

    profiles = doctrine_world["profiles"]
    _write(profiles / "master" / "profile.yml", "name: master\nextends: [engineer]\n")
    disclose(profiles)
    out = render.render_codex("master", push=push)
    assert out is not None
    claude = (out.parent / "claude" / "CLAUDE.md").read_text()
    assert (out / "AGENTS.md").read_text() == codex_master.persona(claude, push)


@pytest.mark.feature("profile-disclosure-start-persona")
@pytest.mark.parametrize("size", [32_768, 32_769])
def test_codex_cap_uses_the_final_master_bytes(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    from scripts.profiles import codex_master, render

    profiles = doctrine_world["profiles"]
    _write(profiles / "master" / "profile.yml", "name: master\nextends: [engineer]\n")
    disclose(profiles)
    monkeypatch.setattr(codex_master, "persona", lambda *_: "界" + "x" * (size - 3))
    out = render.render_codex("master")
    assert out is not None
    assert (out / "AGENTS.md").stat().st_size == size
    assert ("project_doc_max_bytes" in tomllib.loads((out / "config.toml").read_text())) is (size > 32_768)


@pytest.mark.feature("profile-disclosure-validation")
@pytest.mark.parametrize(
    ("key", "refusal"),
    [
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
