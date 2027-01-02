"""A home rendered with disclosure on starts with the compiled kernel and role and keeps path rules as rule files."""

import json
import shutil
import tomllib
from pathlib import Path
from typing import Any

import pytest

from hooks.doctrine.layers import Layer
from hooks.doctrine.schema import FrontDoor
from scripts.doctrine.compile import Compiled, Trigger
from scripts.profiles import compiled
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

PATH_RULE = '---\ndescription: Rules for Python files\npaths:\n  - "**/*.py"\n---\n\nPYTHON RULE MARKER\n'
FLEET_DOCTRINE = """version: 1
kernel:
  floor: {text: KERNEL MARKER}
sections:
  fleet.2: {title: Fleet law, level: role, roles: [rb-role], digest: LAW DIGEST MARKER}
  fleet.3: {title: Cluster, level: trigger, digest: CLUSTER DIGEST MARKER, triggers: {tools: [bash.kubectl]}}
"""
TRIGGERS = ".agentihooks-triggers.json"
DOCTRINE_ROW = "doctrine://"


@pytest.mark.feature("profile-rendered-homes-compiled")
def test_the_compiled_files_keep_their_names_and_live_texts(tmp_path: Path) -> None:
    trigger = Trigger("rule/py", "Annotate.", ("bash.python",), ("**/*.py",), ())
    text = "---\npaths:\n- '**/*.py'\n---\n\nOLD\n"
    built = Compiled("K", "R", {"rule/py": text}, {}, {"rule/py": trigger}, "", FrontDoor())

    compiled.write(tmp_path, built, lambda text: text.replace("OLD", "LIVE"))

    assert (tmp_path / "rules" / "py.md").read_text() == text.replace("OLD", "LIVE")
    row = {"digest": "Annotate.", "tools": ["bash.python"], "paths": ["**/*.py"], "content": []}
    assert json.loads((tmp_path / TRIGGERS).read_text()) == {"rule/py": {"id": "rule/py", **row}}


@pytest.mark.feature("profile-rendered-homes-compiled")
def test_a_later_layer_names_the_source_of_an_id_it_repeats(tmp_path: Path) -> None:
    package, bundle = tmp_path / "package", tmp_path / "bundle"
    _write(package / "doctrine.yaml", "version: 1\nkernel:\n  floor: {text: OLD}\n  base: {text: BASE}\n")
    _write(bundle / "doctrine.yaml", "version: 1\nkernel:\n  floor: {text: NEW}\n")

    found = compiled.rows(compiled.origins([Layer("package", package), Layer("bundle", bundle)], {}))

    assert {row.id: (row.file, row.text) for row in found} == {
        "floor": (bundle / "doctrine.yaml", "NEW"),
        "base": (package / "doctrine.yaml", "BASE"),
    }


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize(
    ("declared", "name"),
    [
        ("sections:\n  rule/py: {level: trigger, digest: DECLARED, triggers: {tools: [bash.python]}}\n", "rule/py"),
        ("rules:\n  py: {level: trigger, digest: DECLARED, triggers: {tools: [bash.python]}}\n", "py"),
        ("", "rule/py"),
    ],
)
def test_a_rule_file_and_its_doctrine_entry_are_one_rule(tmp_path: Path, declared: str, name: str) -> None:
    bundle = tmp_path / "bundle"
    _write(bundle / "doctrine.yaml", f"version: 1\n{declared}")
    file = _write(bundle / ".claude" / "rules" / "py.md", PATH_RULE)

    found = compiled.origins([Layer("bundle", bundle)], {"py.md": file})
    built = compiled.build(found, [("engineer", tmp_path)])

    assert set(built.path_rules) == set(built.triggers) == {name}
    assert "PYTHON RULE MARKER" in built.path_rules[name]
    row = built.triggers[name]
    assert row.paths == ("**/*.py",)
    assert (row.digest, row.tools) == (("DECLARED", ("bash.python",)) if declared else ("Rules for Python files", ()))
    assert [item.file for item in compiled.rows(found)] == [file]


@pytest.fixture
def fleet_world(world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    for name in ("CI_MANIFESTO_PATH", "MANIFESTOS_DIR", "CI_MANIFESTO_SKIP"):
        monkeypatch.delenv(name, raising=False)
    package = tmp_path / "package-features"
    _write(package / "rules" / "pkg-rule.md", "---\ndescription: A package rule\n---\n\nPACKAGE RULE MARKER\n")
    _write(package / "skills" / "pkg-skill" / "SKILL.md", "---\nname: pkg-skill\ndescription: A package skill\n---\n")
    monkeypatch.setattr(world["install"], "PACKAGE_FEATURES_DIR", package)
    bundle = world["bundle"]
    _write(bundle / ".claude" / "rules" / "python-files.md", PATH_RULE)
    law = "LAW BODY MARKER\n" + "law text\n" * 2_500
    _write(
        bundle / "manifestos" / "FLEET-MANIFESTO.md",
        f"# Fleet Manifesto\n\n## 2. Law\n\n{law}\n## 3. Cluster\n\nBODY\n",
    )
    _write(bundle / "doctrine.yaml", FLEET_DOCTRINE)
    _commit(bundle, "fleet doctrine")
    return world


def _switch(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    from hooks import config

    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", on, raising=False)


def _rendered(target: str = "claude", name: str = "rb-role") -> Path:
    from scripts.profiles import render

    out = render.render(target, name)
    assert out is not None
    return out


def _source_names(target: str = "claude") -> set[str]:
    from scripts.profiles import render, sources

    root = render.profile_dir("rb-role")
    assert root is not None
    return {row["source"] for row in json.loads(sources.path(root.name, target, root.parent).read_text())}


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("on", [False, True])
def test_the_start_text_is_compiled_only_with_the_switch_on(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    from scripts.profiles import doctrine, render

    _switch(monkeypatch, on)
    out = _rendered()
    persona = (out / "CLAUDE.md").read_text()

    assert (len(persona) <= 16_000) is on
    assert ("<!-- manifesto:" not in persona) is on
    assert ("LAW BODY MARKER" not in persona) is on
    assert ("PYTHON RULE MARKER" not in persona) is on
    assert ("KERNEL MARKER" in persona and "LAW DIGEST MARKER" in persona) is on
    assert (out / "rules").exists() is on
    assert (out / TRIGGERS).is_file() is on
    assert persona.startswith(render.HEADER) and persona.endswith(f"\n\n{render.FOOTER}\n")
    assert "You are **rb-role**" in persona
    assert "BASE PERSONA MARKER" in persona and "ROLE PERSONA MARKER" in persona
    assert "<!-- profile: rb-base -->" in persona and "<!-- profile: rb-role -->" in persona
    assert render.binding.inspect(out, "rb-role", "claude")["canary"]
    if on:
        rules = {path.name: path.read_text() for path in (out / "rules").iterdir()}
        assert set(rules) == {"python-files.md"}
        assert doctrine.rule_paths(rules["python-files.md"]) == ["**/*.py"]
        assert "PYTHON RULE MARKER" in rules["python-files.md"]
        rows = json.loads((out / TRIGGERS).read_text())
        assert rows["fleet.3"]["tools"] == ["bash.kubectl"]
        assert rows["fleet.3"]["digest"] == "CLUSTER DIGEST MARKER"
        assert rows["rule/python-files"]["paths"] == ["**/*.py"]
        assert "PACKAGE RULE MARKER" in doctrine.read(out, "rule/pkg-rule")
        assert "PYTHON RULE MARKER" in doctrine.read(out, "rule/python-files")
        assert "LAW BODY MARKER" in doctrine.read(out, "fleet#2")


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("on", [False, True])
def test_the_printed_persona_names_a_profile_the_kernel_holds_whole_and_the_home_stays_without_it(
    fleet_world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    from scripts.profiles import render

    base = fleet_world["bundle"] / "profiles" / "rb-base"
    _write(base / "doctrine.yaml", "version: 1\nkernel:\n  profile/rb-base/preamble: {path: CLAUDE.md}\n")
    _commit(fleet_world["bundle"], "base kernel")
    _switch(monkeypatch, on)
    home = (_rendered() / "CLAUDE.md").read_text()

    marker = "<!-- profile: rb-base -->\n"
    assert "BASE PERSONA MARKER" in home
    assert (marker in home) is not on
    assert render.persona("rb-role", tmp_path / "scratch") == home + marker * on


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("on", [False, True])
def test_the_source_rows_name_each_doctrine_id_with_the_switch_on(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    _switch(monkeypatch, on)
    _rendered()
    named = {name for name in _source_names() if name.startswith(DOCTRINE_ROW)}
    expected = {f"{DOCTRINE_ROW}{name}" for name in ("floor", "fleet.2", "fleet.3", "rule/python-files")}
    assert named == (expected if on else set())


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("damage", ["changed rule", "extra rule", "no rules", "no triggers"])
def test_a_compiled_home_stays_fresh_until_its_files_change(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str, damage: str
) -> None:
    from scripts.profiles import render

    _switch(monkeypatch, True)
    claude = _rendered(target).parent / "claude"
    assert render.render(target, "rb-role") is None
    if damage == "changed rule":
        (claude / "rules" / "python-files.md").write_text("CHANGED\n")
    elif damage == "extra rule":
        (claude / "rules" / "extra.md").write_text("EXTRA\n")
    elif damage == "no rules":
        shutil.rmtree(claude / "rules")
    else:
        (claude / TRIGGERS).unlink()
    repaired = _rendered(target).parent / "claude"
    assert [path.name for path in (repaired / "rules").iterdir()] == ["python-files.md"]
    assert (repaired / TRIGGERS).is_file()


@pytest.mark.feature("profile-rendered-homes-compiled")
def test_a_turned_switch_renders_the_home_again(fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.profiles import render

    _switch(monkeypatch, False)
    before = (_rendered() / render.STAMP).read_text()
    _switch(monkeypatch, True)
    assert (_rendered() / "rules").is_dir()
    _switch(monkeypatch, False)
    back = _rendered()
    assert not (back / "rules").exists() and not (back / TRIGGERS).exists()
    assert (back / render.STAMP).read_text() == before


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("on", [False, True])
def test_the_profile_value_beats_the_environment(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    _switch(monkeypatch, not on)
    manifest = fleet_world["role"] / "profile.yml"
    manifest.write_text(manifest.read_text() + f"disclosure: {'on' if on else 'off'}\n")
    out = _rendered()
    assert (out / "rules").exists() is on and (out / TRIGGERS).exists() is on
    assert ("KERNEL MARKER" in (out / "CLAUDE.md").read_text()) is on


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("on", [False, True])
def test_a_profile_value_in_quotes_is_the_same_switch(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    _switch(monkeypatch, not on)
    manifest = fleet_world["role"] / "profile.yml"
    manifest.write_text(manifest.read_text() + f'disclosure: "{"on" if on else "off"}"\n')
    assert (_rendered() / "rules").exists() is on


@pytest.mark.feature("profile-rendered-homes-compiled")
def test_a_list_of_names_does_not_compile_a_home(fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.profiles import render

    _switch(monkeypatch, False)
    manifest = fleet_world["role"] / "profile.yml"
    manifest.write_text(manifest.read_text() + "disclosure:\n  skills: [role-skill]\n")
    out = _rendered()
    assert not (out / "rules").exists() and not (out / TRIGGERS).exists()
    assert compiled.KEY not in json.loads((out / render.STAMP).read_text())


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize(("role", "base", "warned"), [("list", "", True), ("list", "off", False), ("", "", False)])
def test_a_list_of_names_that_leaves_the_switch_off_says_so(
    fleet_world: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    role: str,
    base: str,
    warned: bool,
) -> None:
    _switch(monkeypatch, False)
    for path, value in ((fleet_world["role"], role), (fleet_world["bundle"] / "profiles" / "rb-base", base)):
        if value:
            manifest = path / "profile.yml"
            text = "\n  skills: [role-skill]" if value == "list" else f" {value}"
            manifest.write_text(manifest.read_text() + f"disclosure:{text}\n")
    capsys.readouterr()
    assert not (_rendered() / "rules").exists()
    said = [line for line in capsys.readouterr().err.splitlines() if "disclosure: on" in line]
    assert len(said) == warned
    assert all(line.startswith("WARNING: profile rb-role: ") for line in said)


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("value", ["on", '"on"', "off"])
def test_a_chain_with_connectors_is_read_with_the_switch_as_its_only_value(tmp_path: Path, value: str) -> None:
    from scripts.profiles import doctrine

    _write(tmp_path / "profile.yml", f"name: engineer\ndisclosure: {value}\nconnectors:\n  brain: {{}}\n")
    dirs = [("engineer", tmp_path)]
    assert doctrine.declared(dirs) is None


@pytest.mark.feature("profile-rendered-homes-compiled")
def test_a_compiled_home_serves_the_opening_text_the_compiler_gives() -> None:
    from scripts.profiles import doctrine

    plan = doctrine.Plan([], [], {}, {}, {}, doctrine.Sidecars("INLINE", {}))
    built = Compiled("K", "R", {}, {"CLAUDE.md": "COMPILED", "handoff": "TEMPLATE"}, {}, "", FrontDoor())

    kept = compiled.record(plan, built).sidecars

    assert kept is not None and kept.instructions == "COMPILED"


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("on", [False, True])
def test_codex_leaves_the_repository_limit_alone_with_the_switch_on(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    doctrine = fleet_world["bundle"] / "doctrine.yaml"
    doctrine.write_text(doctrine.read_text().replace("KERNEL MARKER", "KERNEL MARKER " + "界" * 9_000))
    _write(fleet_world["role"] / "CLAUDE.md", "ROLE PERSONA MARKER " + "界" * 3_000)
    _switch(monkeypatch, on)
    out = _rendered("codex")
    assert not on or (out / "AGENTS.md").stat().st_size > 32_768
    assert ("project_doc_max_bytes" not in tomllib.loads((out / "config.toml").read_text())) is on


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("on", [False, True])
def test_a_codex_home_reaches_the_path_rules_through_the_trigger_rows(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    from scripts.profiles import doctrine

    _switch(monkeypatch, on)
    out = _rendered("codex")
    assert (out / TRIGGERS).exists() is on
    if on:
        rows = json.loads((out / TRIGGERS).read_text())
        assert rows["rule/python-files"]["paths"] == ["**/*.py"]
        row = "rule — Rules — before its tool or file: python-files → doctrine://rule/…\n"
        assert row in (out / "AGENTS.md").read_text()
        assert "PYTHON RULE MARKER" in doctrine.read(out, "doctrine://rule/python-files")
        assert "LAW BODY MARKER" in doctrine.read(out, "doctrine://fleet.2")
        (out / TRIGGERS).unlink()
        assert (_rendered("codex") / TRIGGERS).is_file()


@pytest.mark.feature("profile-rendered-homes-compiled")
def test_a_front_door_named_by_a_profile_holds_with_the_switch_on(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import render

    manifest = fleet_world["bundle"] / "profiles" / "rb-base" / "profile.yml"
    manifest.write_text(manifest.read_text() + "disclosure:\n  skills: [role-skill]\n")
    _switch(monkeypatch, True)
    out = _rendered()
    named = json.loads((out / "settings.json").read_text())["skillOverrides"]
    assert {path.parent.name for path in (out / "skills").glob("*/SKILL.md")} == {"role-skill", *named}
    assert named and "role-skill" not in named
    assert render.binding.inspect(out, "rb-role", "claude")["skills"] == ["role-skill"]
    assert "<!-- doctrine: " not in (out / "CLAUDE.md").read_text()


@pytest.mark.feature("compiled-start-says-when-to-read")
@pytest.mark.parametrize(("target", "name"), [("claude", "CLAUDE.md"), ("codex", "AGENTS.md")])
def test_a_compiled_home_tells_its_agent_to_read_before_it_answers(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str, name: str
) -> None:
    _switch(monkeypatch, True)
    text = (_rendered(target) / name).read_text()
    sentence = (
        "A row only names a document: read it before you say what a rule holds, what to do or what is allowed, "
        "or do or refuse a request."
    )
    assert text.count(sentence) == 1
    following = text.partition(f"{sentence}\n\n")[2].splitlines()[0]
    assert " → doctrine://" in following


@pytest.mark.feature("profile-rendered-homes-compiled")
def test_a_start_text_above_its_limit_is_refused(fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.profiles import render

    _switch(monkeypatch, True)
    assert render.START_CEILING == 16_000
    monkeypatch.setattr(render, "START_CEILING", 500)
    with pytest.raises(ValueError, match=r"rb-role.*500"):
        render.render_claude("rb-role")
    assert render.profile_dir("rb-role") is None


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("push", [False, True])
def test_the_finished_start_of_a_codex_master_is_held_to_the_limit(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, push: bool
) -> None:
    from scripts.profiles import codex_master, render

    _switch(monkeypatch, True)
    finished = len(codex_master.persona((_rendered(name="master") / "CLAUDE.md").read_text(), push))
    monkeypatch.setattr(render, "START_CEILING", finished - 1)
    with pytest.raises(ValueError, match=rf"master.*{finished} characters.*{finished - 1}"):
        render.render_codex("master", push=push)
    monkeypatch.setattr(render, "START_CEILING", finished)
    home = render.render_codex("master", force=True, push=push)
    assert home is not None
    assert len((home / "AGENTS.md").read_text()) == finished


@pytest.mark.feature("profile-rendered-homes-compiled")
def test_a_preview_writes_no_rule_or_trigger_file(
    fleet_world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import render

    _switch(monkeypatch, True)
    out = _rendered()
    scratch = tmp_path / "preview"
    assert render.persona("rb-role", scratch) == (out / "CLAUDE.md").read_text()
    assert [path.name for path in scratch.rglob("*") if path.is_file()] == ["claude.sources.json"]


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("role", ["ROLE PERSONA MARKER 界界界\n", ""])
def test_the_doctrine_check_measures_a_compiled_home_by_its_own_parts(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str, role: str
) -> None:
    from hooks.context.injection_budget import units
    from scripts.profiles import doctrine_check

    for path in (fleet_world["role"], fleet_world["bundle"] / "profiles" / "rb-base"):
        _write(path / "CLAUDE.md", role)
    built: list[Compiled] = []
    start_text = compiled.start_text

    def kept(found: Compiled, markers: tuple[str, str]) -> str:
        built.append(found)
        return start_text(found, markers)

    monkeypatch.setattr(compiled, "start_text", kept)
    _switch(monkeypatch, True)
    sizes = doctrine_check.measured(_rendered(target))

    assert sizes["kernel"] == units(built[0].kernel.strip())
    assert sizes["role"] == units(built[0].role.strip())
    assert sizes["trigger"] == max(units(row.digest) for row in built[0].triggers.values())
