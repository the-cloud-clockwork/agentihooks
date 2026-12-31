"""A layer's doctrine.yaml sidecar: what it adds to a disclosed home and what refuses the render."""

import json
from pathlib import Path

import pytest

from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_disclosure import disclosed as disclosed
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

SECTION = "ANTON-CORE-CI-MANIFESTO#2.1"
SIDECAR = """version: 1
instructions: Read a doctrine section before the first change it covers.
sections:
  CI Manifesto §2.1:
    digest: Fix in a worktree, never on the target.
    triggers: [bash.kubectl+bash.helm, edit]
    enforcements: [no-live-patches, kubectl_mutation_guard]
    assets: [templates/change.md]
"""


def _render(world: dict[str, Path], text: str) -> Path:
    from scripts.profiles import render

    bundle = world["bundle"]
    _write(bundle / "doctrine.yaml", text)
    _write(bundle / "templates" / "change.md", "CHANGE TEMPLATE\n")
    _write(bundle / "enforcements.json", json.dumps({"enforcements": [{"id": "no-live-patches"}]}))
    disclose(world["profiles"])
    home = render.render_claude("engineer")
    assert home is not None
    return home


def _section(fields: str) -> str:
    return f"version: 1\nsections:\n  {SECTION}:\n    {fields}\n"


@pytest.mark.feature("profile-doctrine-sidecar")
def test_a_sidecar_adds_its_triggers_to_the_persona_and_its_assets_to_the_home(
    doctrine_world: dict[str, Path],
) -> None:
    from scripts.profiles import doctrine, measure

    home = _render(doctrine_world, SIDECAR)

    assert any(line.startswith("  trigger index") for line in measure.static(home))
    persona = (home / "CLAUDE.md").read_text()
    assert "# Doctrine triggers" in persona
    assert f"- bash.kubectl+bash.helm, edit: {SECTION}" in persona.splitlines()
    assert "Fix in a worktree, never on the target." not in persona
    found = doctrine.record(home)
    row = found["sidecar"]["sections"][SECTION]
    assert row["enforcements"] == ["no-live-patches", "kubectl_mutation_guard"]
    assert (home / row["assets"]["templates/change.md"]).read_text() == "CHANGE TEMPLATE\n"
    assert found["sidecar"]["instructions"].startswith("Read a doctrine section")
    assert found["load"]["trigger"][0] > 0


@pytest.mark.feature("start-trigger-block-names-no-digest")
def test_the_trigger_block_names_matchers_and_document_and_the_home_keeps_the_digest_for_the_hook(
    doctrine_world: dict[str, Path],
) -> None:
    from scripts.profiles import doctrine

    home = _render(doctrine_world, SIDECAR)
    persona = (home / "CLAUDE.md").read_text()
    block = persona[persona.index("# Doctrine triggers") :].splitlines()
    assert f"- bash.kubectl+bash.helm, edit: {SECTION}" in block
    assert "Fix in a worktree, never on the target." not in persona
    kept = doctrine.record(home)["sidecar"]["sections"][SECTION]["digest"]
    assert kept == "Fix in a worktree, never on the target."
    assert doctrine.trigger_text([("rule/one", ["bash.git"], "A digest.")]).splitlines()[-1] == "- bash.git: rule/one"


@pytest.mark.feature("profile-doctrine-sidecar")
def test_a_home_without_a_sidecar_keeps_its_record_and_persona(disclosed: Path) -> None:
    from scripts.profiles import doctrine

    found = doctrine.record(disclosed)

    assert list(found) == ["home", "aliases", "load", "docs"]
    assert list(found["load"]) == ["start", "role", "path", "index"]
    assert found["aliases"] == {"ci": "ANTON-CORE-CI-MANIFESTO", "anton-core-ci": "ANTON-CORE-CI-MANIFESTO"}
    assert not (disclosed / "doctrine" / "assets").exists()
    assert "# Doctrine triggers" not in (disclosed / "CLAUDE.md").read_text()


@pytest.mark.feature("profile-doctrine-sidecar")
def test_a_later_layer_replaces_a_section_and_two_renders_agree(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import doctrine

    _write(doctrine_world["package"] / "doctrine.yaml", _section("triggers: [bash.git]"))
    profile = f"version: 1\nsections:\n  {SECTION}:\n    digest: The role says so.\n    triggers: [write]\n"
    _write(doctrine_world["profiles"] / "engineer" / "doctrine.yaml", profile)
    home = _render(doctrine_world, SIDECAR)

    row = doctrine.record(home)["sidecar"]["sections"][SECTION]
    assert (row["digest"], row["triggers"], row["enforcements"]) == ("The role says so.", ["write"], [])
    first = (home / "doctrine" / "index.json").read_bytes(), (home / "CLAUDE.md").read_bytes()
    doctrine_world["bundle"].joinpath("unrelated.txt").write_text("x")
    _commit(doctrine_world["bundle"], "unrelated")
    from scripts.profiles import render

    again = render.render_claude("engineer")
    assert again is not None
    second = (again / "doctrine" / "index.json").read_text(), (again / "CLAUDE.md").read_text()
    assert [text.replace(str(again), str(home)).split("Profile binding canary")[0] for text in second] == [
        raw.decode().split("Profile binding canary")[0] for raw in first
    ]


@pytest.mark.feature("profile-doctrine-sidecar")
@pytest.mark.parametrize("section_id", ["FRONT-DOOR#1", "front-door#1", "front-door.1"])
def test_a_section_the_role_does_not_receive_is_skipped(doctrine_world: dict[str, Path], section_id: str) -> None:
    from scripts.profiles import doctrine

    text = "---\nroles: [master]\n---\n\n# Front Door Manifesto\n\n## 1. Only The Master\n\nMASTER MARKER\n"
    _write(doctrine_world["bundle"] / "manifestos" / "FRONT-DOOR.md", text)
    sidecar = SIDECAR.replace(
        "sections:\n", "documents:\n  front-door:\n    path: manifestos/FRONT-DOOR.md\nsections:\n"
    )
    sidecar += f"  {section_id}:\n    document: front-door\n    triggers: [bash.gh]\n"

    home = _render(doctrine_world, sidecar)

    assert list(doctrine.record(home)["sidecar"]["sections"]) == [SECTION]


@pytest.mark.feature("profile-doctrine-sidecar")
@pytest.mark.parametrize("section_id", ["FRONT-DOOR#9", "front-door#9", "front-door.9"])
def test_a_withheld_manifesto_still_refuses_an_unknown_section(
    doctrine_world: dict[str, Path], section_id: str
) -> None:
    text = "---\nroles: [master]\n---\n\n# Front Door Manifesto\n\n## 1. Only The Master\n\nMASTER MARKER\n"
    _write(doctrine_world["bundle"] / "manifestos" / "FRONT-DOOR.md", text)
    sidecar = SIDECAR.replace(
        "sections:\n", "documents:\n  front-door:\n    path: manifestos/FRONT-DOOR.md\nsections:\n"
    )
    sidecar += f"  {section_id}:\n    document: front-door\n"

    with pytest.raises(ValueError, match=f"unknown doctrine id {section_id}"):
        _render(doctrine_world, sidecar)


def _declared_in_the_package(world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, role: str) -> None:
    from hooks import config

    text = f"---\nroles: [{role}]\n---\n\n# Development Manifesto\n\n## 4. The Cycle\n\n### 4.1 Direct Work\n\nWORK\n"
    _write(world["package"] / "manifestos" / "DEVELOPMENT-MANIFESTO.md", text)
    documents = "version: 1\ndocuments:\n  dev:\n    path: manifestos/DEVELOPMENT-MANIFESTO.md\n"
    _write(world["package"] / "doctrine.yaml", documents)
    monkeypatch.setattr(config, "PACKAGE_MANIFESTOS", world["package"] / "manifestos")


@pytest.mark.feature("profile-doctrine-sidecar")
@pytest.mark.parametrize("section_id", ["dev.4", "dev#4", "development.4", "DEVELOPMENT-MANIFESTO#4"])
def test_a_bundle_entry_names_a_package_manifesto_by_its_declared_id(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, section_id: str
) -> None:
    from scripts.profiles import doctrine

    _declared_in_the_package(doctrine_world, monkeypatch, "engineer")

    found = doctrine.record(_render(doctrine_world, SIDECAR + f"  {section_id}:\n    triggers: [bash.gh]\n"))

    assert found["sidecar"]["sections"]["DEVELOPMENT-MANIFESTO#4"]["triggers"] == ["bash.gh"]
    assert sorted(found["aliases"]) == ["anton-core-ci", "ci", "development"]


@pytest.mark.feature("profile-doctrine-sidecar")
@pytest.mark.parametrize("section_id", ["dev.4", "development.4", "DEVELOPMENT-MANIFESTO#4"])
def test_a_bundle_entry_for_a_package_manifesto_the_role_does_not_receive_is_skipped(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, section_id: str
) -> None:
    from scripts.profiles import doctrine

    _declared_in_the_package(doctrine_world, monkeypatch, "master")

    home = _render(doctrine_world, SIDECAR + f"  {section_id}:\n    triggers: [bash.gh]\n")

    assert list(doctrine.record(home)["sidecar"]["sections"]) == [SECTION]


@pytest.mark.feature("profile-doctrine-sidecar")
@pytest.mark.parametrize("role", ["engineer", "master"])
@pytest.mark.parametrize("section_id", ["dev.9", "development.9", "DEVELOPMENT-MANIFESTO#9", "devel.4"])
def test_a_bundle_entry_with_an_unknown_id_stays_refused(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, section_id: str, role: str
) -> None:
    _declared_in_the_package(doctrine_world, monkeypatch, role)

    with pytest.raises(ValueError, match=f"unknown doctrine id {section_id}"):
        _render(doctrine_world, SIDECAR + f"  {section_id}:\n    triggers: [bash.gh]\n")


@pytest.mark.feature("profile-doctrine-sidecar")
@pytest.mark.parametrize("role", ["engineer", "master"])
def test_a_section_only_the_replaced_manifesto_holds_stays_refused(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    _declared_in_the_package(doctrine_world, monkeypatch, "engineer")
    text = f"---\nroles: [{role}]\n---\n\n# Development Manifesto\n\n## 5. Another Cycle\n\nOTHER\n"
    _write(doctrine_world["bundle"] / "manifestos" / "DEVELOPMENT-MANIFESTO.md", text)

    with pytest.raises(ValueError, match="unknown doctrine id dev.4"):
        _render(doctrine_world, SIDECAR + "  dev.4:\n    triggers: [bash.gh]\n")


@pytest.mark.feature("profile-doctrine-sidecar")
@pytest.mark.parametrize("section_id", ["dev.4", "development.4"])
def test_a_package_entry_for_a_section_the_bundle_replaced_is_skipped(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, section_id: str
) -> None:
    from scripts.profiles import doctrine

    _declared_in_the_package(doctrine_world, monkeypatch, "engineer")
    package = doctrine_world["package"] / "doctrine.yaml"
    package.write_text(package.read_text() + f"sections:\n  {section_id}:\n    triggers: [bash.gh]\n")
    text = "---\nroles: [engineer]\n---\n\n# Development Manifesto\n\n## 5. Another Cycle\n\nOTHER\n"
    _write(doctrine_world["bundle"] / "manifestos" / "DEVELOPMENT-MANIFESTO.md", text)

    home = _render(doctrine_world, SIDECAR)

    assert list(doctrine.record(home)["sidecar"]["sections"]) == [SECTION]


@pytest.mark.feature("profile-doctrine-sidecar")
@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        (
            "- a list\n",
            "must be a mapping of version, instructions, documents, sections, kernel, rules, templates, front_door",
        ),
        ("version: 1\nsections: [\n", "is not valid YAML"),
        ("sections: {}\n", "version must be 1"),
        ("version: 2\n", "version must be 1"),
        ("version: true\n", "version must be 1"),
        (
            "version: 1\ntrigger: []\n",
            "key trigger is unknown; known: version, instructions, documents, sections, kernel, rules, templates, front_door",
        ),
        ("version: 1\ninstructions: [a]\n", "instructions must be text"),
        ("version: 1\nsections: malformed\n", "sections must be a mapping"),
        (
            _section("owner: me"),
            "key owner is unknown; known: digest, triggers, enforcements, assets, level, roles, document, title, text, path, heading",
        ),
        (_section("digest: [a]"), "digest must be text"),
        (_section("triggers: edit"), "triggers must be a list of names"),
        (_section("triggers: ['bash.']"), "broken trigger: missing CLI name in matcher 'bash.'"),
        (_section("triggers: ['mcp__']"), "broken trigger: incomplete MCP matcher"),
        (_section("enforcements: [no-such-rule]"), "unknown enforcement no-such-rule"),
        (_section("enforcements: [gone_guard]"), "unknown enforcement gone_guard"),
        (_section("assets: [/etc/hostname]"), "unsafe asset path /etc/hostname"),
        (_section("assets: [../outside.md]"), "unsafe asset path ../outside.md"),
        (_section("assets: [templates/gone.md]"), "missing asset templates/gone.md"),
        ("version: 1\nsections:\n  ANTON-CORE-CI-MANIFESTO#9: {}\n", "unknown doctrine id ANTON-CORE-CI-MANIFESTO#9"),
        ("version: 1\nsections:\n  ANTON-CORE-CI-MANIFESTO: {}\n", "names a group; name one document"),
        (f"version: 1\nsections:\n  {SECTION}: {{}}\n  ci#2.1: {{}}\n", f"names {SECTION} twice"),
    ],
)
def test_a_faulty_sidecar_refuses_the_render_naming_the_fault(
    doctrine_world: dict[str, Path], text: str, refusal: str
) -> None:
    with pytest.raises(ValueError) as refused:
        _render(doctrine_world, text)

    assert refusal in str(refused.value)
    assert str(doctrine_world["bundle"] / "doctrine.yaml") in str(refused.value)


@pytest.mark.feature("profile-doctrine-sidecar")
def test_a_sidecar_that_is_not_text_is_refused(tmp_path: Path) -> None:
    from scripts.profiles import sidecar

    (tmp_path / "doctrine.yaml").write_bytes(b"version: 1\ninstructions: \xff\n")

    with pytest.raises(sidecar.DoctrineError, match="doctrine.yaml: is not valid YAML"):
        sidecar.load(tmp_path, frozenset())


@pytest.mark.feature("profile-doctrine-sidecar")
def test_an_asset_linked_outside_its_layer_refuses_the_render(doctrine_world: dict[str, Path], tmp_path: Path) -> None:
    _write(tmp_path / "secret.md", "OUTSIDE\n")
    link = doctrine_world["bundle"] / "templates" / "linked.md"
    link.parent.mkdir()
    link.symlink_to(tmp_path / "secret.md")

    with pytest.raises(ValueError, match="unsafe asset path templates/linked.md"):
        _render(doctrine_world, _section("assets: [templates/linked.md]"))


@pytest.mark.feature("profile-doctrine-ambiguous-citation")
def test_a_citation_two_documents_answer_is_refused_naming_both(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import doctrine, render

    other = "# Base — CI Manifesto\n\n## 2.1 Fast Lane\n\nOTHER MARKER\n"
    _write(doctrine_world["bundle"] / "manifestos" / "BASE-CI-MANIFESTO.md", other)
    disclose(doctrine_world["profiles"])
    home = render.render_claude("engineer")
    assert home is not None

    for cited in ("CI Manifesto §2.1", "ci#2.1"):
        with pytest.raises(doctrine.AmbiguousCitation) as refused:
            doctrine.read(home, cited)
        assert f"ambiguous citation {cited}: {SECTION}, BASE-CI-MANIFESTO#2.1" in str(refused.value)
    assert "TWO ONE MARKER" in doctrine.read(home, SECTION)
    assert "OTHER MARKER" in doctrine.read(home, "BASE-CI-MANIFESTO#2.1")
    assert "FIVE MARKER" in doctrine.read(home, "CI Manifesto §5")


@pytest.mark.feature("profile-doctrine-ambiguous-citation")
def test_a_section_number_used_twice_makes_its_citation_ambiguous() -> None:
    from scripts.profiles import doctrine

    ids = ["CORE#2", "CORE#2-2", "CORE#3"]

    with pytest.raises(doctrine.AmbiguousCitation, match="CORE#2, CORE#2-2"):
        doctrine.resolve("Core Manifesto §2", ids, {"core": ["CORE"]})
    assert doctrine.resolve("CORE#2", ids, {"core": ["CORE"]}) == "CORE#2"
    assert doctrine.resolve("Core Manifesto §3", ids, {"core": ["CORE"]}) == "CORE#3"


@pytest.mark.feature("doctrine-core-loader")
def test_profile_sidecar_preserves_level_and_manifesto_role_defaults(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import doctrine

    manifesto = doctrine_world["bundle"] / "manifestos" / "ANTON-CORE-CI-MANIFESTO.md"
    manifesto.write_text("---\nroles: [engineer]\n---\n" + manifesto.read_text())
    home = _render(doctrine_world, _section("level: role\n    digest: Check the branch"))
    row = doctrine.record(home)["sidecar"]["sections"][SECTION]
    assert row["level"] == "role"
    assert row["roles"] == ["engineer"]


@pytest.mark.feature("doctrine-core-loader")
@pytest.mark.parametrize("level", ["always", "role", "trigger"])
def test_profile_sidecar_requires_eager_digests(doctrine_world: dict[str, Path], level: str) -> None:
    with pytest.raises(ValueError, match="digest.*required"):
        _render(doctrine_world, _section(f"level: {level}"))


@pytest.mark.feature("doctrine-core-loader")
def test_profile_sidecar_rejects_unknown_disclosure(doctrine_world: dict[str, Path]) -> None:
    with pytest.raises(ValueError, match="unknown.*level|level.*unknown"):
        _render(doctrine_world, _section("level: hidden"))


@pytest.mark.feature("doctrine-core-loader")
def test_profile_resolver_rejects_bare_section_as_ambiguous() -> None:
    from scripts.profiles import doctrine

    with pytest.raises(doctrine.AmbiguousCitation, match="ambiguous"):
        doctrine.resolve("§3.1", ["CI#3.1"], {"ci": ["CI"]})


@pytest.mark.feature("doctrine-core-loader")
def test_profile_preserves_canonical_section_trigger_sources(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import doctrine

    text = _section(
        "level: trigger\n    digest: Check the branch\n    triggers:\n      tools: [bash.git]\n      paths: ['**/*.py']\n      content: ['^import fastmcp']"
    )
    text = text.replace(SECTION, "ci.2.1").replace("version: 1", "version: 1\nfront_door: [worktree, handoff]")
    home = _render(doctrine_world, text)
    row = doctrine.record(home)["sidecar"]["sections"][SECTION]
    assert row["triggers"] == ["bash.git"]
    assert row["paths"] == ["**/*.py"]
    assert row["content"] == ["^import fastmcp"]


@pytest.mark.feature("doctrine-core-loader")
def test_profile_preserves_section_human_version(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import doctrine

    home = _render(doctrine_world, _section("version: 2026-10-15\n    supersedes: [ci.2]"))
    row = doctrine.record(home)["sidecar"]["sections"][SECTION]
    assert row["version"] == "2026-10-15"
    assert row["supersedes"] == ["ci.2"]
