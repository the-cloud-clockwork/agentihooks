"""The drift gate: a clean set of layers gives no finding and each planted violation gives its own kind."""

from collections.abc import Callable
from pathlib import Path

import pytest

from hooks.context import guards_registry
from hooks.doctrine import budget, gate
from hooks.doctrine.layers import Layer
from hooks.doctrine.loader import load
from hooks.doctrine.schema import Doctrine, KernelEntry, Section
from tests.test_profile_render import _write

DOCTRINE = """version: 1
instructions: Read a section before the first change it covers.
documents:
  ci: {title: CI Manifesto, path: manifestos/CI-MANIFESTO.md}
sections:
  ci.2:
    title: Code Only
    level: trigger
    digest: Fix in code, never on the target.
    triggers: {tools: [bash.git+edit], paths: ["**/*.py"], content: ["^import fastmcp"]}
    enforcements: [branch_guard, "conditions:pre-bash-deploy_guard.py"]
    assets: [templates/change.md]
  ci.2.1: {title: 2.1 Fast Lane}
  shared/security: {digest: Pass a secret by reference.}
rules:
  rule/python: {digest: Lint with ruff.}
templates:
  change: {path: templates/change.md}
front_door: {skills: [ship], templates: [change]}
"""
MANIFESTO = "# CI Manifesto\n\n## 2. Code Only\n\nTWO\n\n### 2.1 Fast Lane\n\nTWO ONE\n"
DEVELOPMENT = "# Development Manifesto\n\n## 4. The Cycle\n\nFOUR\n\n### 4.4 Review\n\nFOUR FOUR\n"
LONG = " ".join(f"word{number}" for number in range(60))
SKILL = "---\nname: ship\ndescription: Ships a change\n---\n"


@pytest.fixture
def layers(tmp_path: Path) -> list[Layer]:
    bundle, profile = tmp_path / "bundle", tmp_path / "engineer"
    _write(bundle / "doctrine.yaml", DOCTRINE)
    _write(bundle / "manifestos" / "CI-MANIFESTO.md", MANIFESTO)
    _write(bundle / ".claude" / "CLAUDE.md", "## Security\n\nSECRETS\n")
    _write(bundle / ".claude" / "rules" / "python.md", '---\npaths: ["**/*.py"]\n---\n\n# Python\n')
    _write(bundle / ".claude" / "skills" / "ship" / "SKILL.md", SKILL)
    _write(bundle / ".claude" / "conditions" / "pre-bash-deploy_guard.py", "print('{}')\n")
    _write(bundle / "templates" / "change.md", "CHANGE\n")
    _write(profile / "profile.yml", "name: engineer\ndisclosure:\n  skills: [ship]\n")
    _write(profile / "CLAUDE.md", "Follow CI Manifesto §2 and §2.1, and `notes.md` §7.\n\n```\n§9\n```\n")
    return [Layer("bundle", bundle), Layer("engineer", profile)]


def _found(layers: list[Layer], compiled: gate.Compiled | None = None) -> list[tuple[str, str]]:
    return [(found.kind, found.where) for found in gate.check(load(layers), layers, compiled)]


def _swap(old: str, new: str) -> Callable[[Path], None]:
    def plant(root: Path) -> None:
        path = root / "bundle" / "doctrine.yaml"
        assert old in path.read_text()
        path.write_text(path.read_text().replace(old, new))

    return plant


def _file(name: str, text: str) -> Callable[[Path], None]:
    def plant(root: Path) -> None:
        _write(root / name, text)

    return plant


@pytest.mark.feature("doctrine-drift-gate")
def test_a_clean_set_of_layers_gives_no_finding(layers: list[Layer]) -> None:
    assert gate.check(load(layers), layers) == []


@pytest.mark.feature("doctrine-drift-gate")
def test_the_package_manifestos_are_those_the_render_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = [Layer("package", tmp_path / "package")]
    _write(tmp_path / "package" / "manifestos" / "CI-MANIFESTO.md", MANIFESTO)
    _write(tmp_path / "package" / "doctrine.yaml", "version: 1\nsections:\n  CI Manifesto §2.1: {digest: Fast.}\n")
    assert gate.check(load(package), package) == []

    monkeypatch.setattr(gate, "PACKAGE_FEATURES_DIR", tmp_path / "package")

    assert _found(package) == [("heading", "CI Manifesto §2.1")]


@pytest.mark.feature("doctrine-drift-gate")
@pytest.mark.parametrize(
    ("plant", "kind", "where"),
    [
        (_swap("ci.2.1: {title: 2.1 Fast Lane}", "ci.9: {}"), "heading", "ci.9"),
        (_swap("title: Code Only", "title: Code First"), "heading", "ci.2"),
        (_swap("shared/security:", "shared/safety:"), "heading", "shared/safety"),
        (_swap("rule/python:", "rule/gone:"), "heading", "rule/gone"),
        (_swap("bash.git+edit", "bash.git++edit"), "trigger", "ci.2"),
        (_swap('paths: ["**/*.py"]', 'paths: ["src/[a.py"]'), "path", "ci.2"),
        (_file("bundle/.claude/rules/python.md", '---\npaths: ["{a,b"]\n---\n'), "path", "rule/python"),
        (_swap("^import fastmcp", "^(import"), "content", "ci.2"),
        (_swap("branch_guard,", "gone_guard,"), "enforcement", "ci.2"),
        (_swap("conditions:pre-bash-deploy_guard.py", "conditions:gone.py"), "enforcement", "ci.2"),
        (_swap("Lint with ruff.", "d" * 401), "digest", "rule/python"),
        (_swap("Read a section before the first change it covers.", "i" * 2001), "budget", "instructions"),
        (_swap("front_door: {skills: [ship]", "front_door: {skills: [sail]"), "front_door", "sail"),
        (
            _file("engineer/profile.yml", "name: engineer\ndisclosure:\n  skills: [gone]\n"),
            "front_door",
            "gone",
        ),
        (_swap("templates: [change]", "templates: [gone]"), "template", "gone"),
        (_file("engineer/CLAUDE.md", "Review follows §4.4.\n"), "citation", "engineer/CLAUDE.md"),
        (
            _file("bundle/manifestos/BASE-MANIFESTO.md", "# Base — CI Manifesto\n\n## 2.1 Other\n"),
            "citation",
            "engineer/CLAUDE.md",
        ),
    ],
)
def test_a_planted_violation_gives_its_own_kind(
    layers: list[Layer], tmp_path: Path, plant: Callable[[Path], None], kind: str, where: str
) -> None:
    plant(tmp_path)

    found = _found(layers)

    assert (kind, where) in found
    allowed = {kind, "budget"}
    if where == "ci.9":
        assert ("coverage", "ci.2.1") in found
        allowed.add("coverage")
    assert {name for name, _ in found} <= allowed


@pytest.mark.feature("doctrine-drift-gate")
@pytest.mark.parametrize(
    ("text", "unheld"),
    [
        ("The cycle is §4. Review follows §4.4, as the Manifesto §4.4 says.\n", []),
        ("Review follows §4.4 and §4.9.\n", ["4.9"]),
        ("Review follows the Manifesto §4.9.\n", ["4.9"]),
    ],
)
def test_a_bare_paragraph_in_a_profile_reads_as_the_development_manifesto(
    layers: list[Layer], tmp_path: Path, text: str, unheld: list[str]
) -> None:
    _file("bundle/manifestos/DEVELOPMENT-MANIFESTO.md", DEVELOPMENT)(tmp_path)
    _file("engineer/CLAUDE.md", text)(tmp_path)

    found = gate.check(load(layers), layers)

    message = "the profile engineer cites §{}, which the Development Manifesto does not hold"
    assert found == [gate.Finding("citation", "engineer/CLAUDE.md", message.format(number)) for number in unheld]


@pytest.mark.feature("doctrine-drift-gate")
def test_a_template_gone_after_the_load_is_a_finding(layers: list[Layer], tmp_path: Path) -> None:
    loaded = load(layers)
    (tmp_path / "bundle" / "templates" / "change.md").unlink()

    found = [(row.kind, row.where) for row in gate.check(loaded, layers)]

    assert ("template", "change") in found


@pytest.mark.feature("doctrine-drift-gate")
def test_each_compiled_output_is_held_to_its_budget(layers: list[Layer]) -> None:
    fits = {"kernel": "k" * budget.KERNEL, "role": "r" * budget.ROLE, "trigger": "t" * budget.TRIGGER}
    assert _found(layers, gate.Compiled(fits, {})) == []

    over = {name: text + "x" for name, text in fits.items()}

    assert _found(layers, gate.Compiled(over, {})) == [("budget", name) for name in over]


@pytest.mark.feature("doctrine-drift-gate")
@pytest.mark.parametrize("uncompiled", [False, True])
def test_a_kernel_or_role_over_budget_is_a_note_only_where_the_home_is_not_compiled(
    layers: list[Layer], uncompiled: bool
) -> None:
    sizes = {"kernel": budget.KERNEL, "role": budget.ROLE, "trigger": budget.TRIGGER}
    over = {name: "x" * (size + 1) for name, size in sizes.items()}

    found = gate.check(load(layers), layers, gate.Compiled(over, {}, uncompiled=uncompiled))

    assert [(row.kind, row.where, row.soft) for row in found] == [
        ("budget", "kernel", uncompiled),
        ("budget", "role", uncompiled),
        ("budget", "trigger", False),
    ]


@pytest.mark.feature("doctrine-drift-gate")
def test_a_long_section_is_a_soft_finding(layers: list[Layer]) -> None:
    compiled = gate.Compiled({}, {"ci.2": "x " * (budget.SECTION_SOFT // 2 + 1)})

    (found,) = gate.check(load(layers), layers, compiled)

    assert (found.kind, found.where, found.soft) == ("budget", "ci.2", True)


@pytest.mark.feature("doctrine-drift-gate")
@pytest.mark.parametrize("output", ["kernel", "role", "trigger"])
def test_long_text_that_stands_twice_is_a_finding(layers: list[Layer], output: str) -> None:
    spread = f"Lead. {LONG.upper().replace(' ', chr(10))} End."

    assert _found(layers, gate.Compiled({output: f"A. {LONG} B."}, {"ci.2.1": spread})) == [("duplicate", "ci.2.1")]


@pytest.mark.feature("doctrine-drift-gate")
def test_a_skill_that_repeats_the_role_is_a_soft_finding(layers: list[Layer]) -> None:
    (found,) = gate.check(load(layers), layers, gate.Compiled({"role": LONG}, {"skill/ship": LONG}))

    assert (found.kind, found.where, found.soft) == ("duplicate", "skill/ship", True)


@pytest.mark.feature("doctrine-drift-gate")
@pytest.mark.parametrize(("size", "twice"), [(239, False), (240, True)])
def test_the_shared_run_counts_from_240_characters(layers: list[Layer], size: int, twice: bool) -> None:
    run = LONG[: size - 1] + "z"
    compiled = gate.Compiled({"role": f"#{run}#"}, {"ci.2.1": f"!!!{run}!"})

    assert bool(_found(layers, compiled)) is twice


@pytest.mark.feature("doctrine-drift-gate")
def test_a_run_inside_a_longer_one_is_found_in_its_own_output(layers: list[Layer]) -> None:
    compiled = gate.Compiled({"kernel": f"#{LONG[:250]}#", "role": f"#{LONG[5:245]}#"}, {"ci.2.1": LONG})

    found = [row.message.split(" and ")[0] for row in gate.check(load(layers), layers, compiled)]

    assert sorted(found) == ["the kernel output", "the role output"]


@pytest.mark.feature("doctrine-drift-gate")
@pytest.mark.parametrize(
    ("pattern", "sound"),
    [
        ("**/*.py", True),
        ("src/{a,b}/[!a]*.md", True),
        ("", False),
        ("/etc/x", False),
        ("./src/*.py", False),
        ("../a", False),
        ("docs/", False),
        ("a**b", False),
        ("{a", False),
    ],
)
def test_a_glob_must_name_paths_inside_a_repository(
    layers: list[Layer], tmp_path: Path, pattern: str, sound: bool
) -> None:
    _swap('paths: ["**/*.py"]', f'paths: ["x", "{pattern}"]' if pattern else 'paths: [" "]')(tmp_path)

    assert _found(layers) == ([] if sound else [("path", "ci.2")])


@pytest.mark.feature("doctrine-drift-gate")
def test_a_digest_may_repeat_its_section(layers: list[Layer], tmp_path: Path) -> None:
    _swap("Fix in code, never on the target.", LONG[:300])(tmp_path)

    assert _found(layers, gate.Compiled({"trigger": f"- edit: {LONG[:300]}"}, {"ci.2": LONG})) == []


@pytest.mark.feature("doctrine-drift-gate")
def test_text_of_the_sidecar_itself_is_compared_without_a_compiled_home(layers: list[Layer], tmp_path: Path) -> None:
    _swap("rules:\n", f"kernel:\n  floor: {{text: {LONG}}}\nrules:\n")(tmp_path)
    _file("bundle/.claude/CLAUDE.md", f"## Security\n\n{LONG}\n")(tmp_path)

    assert _found(layers) == [("duplicate", "shared/security")]


@pytest.mark.feature("doctrine-drift-gate")
def test_the_registry_names_every_guard_module_that_exists() -> None:
    folder = Path(guards_registry.__file__).parent
    named = {"branch_guard", "prod_lockdown", "credential_guard", "kubectl_mutation_guard", "retry_breaker"}

    assert named | {"serena_edit_guard"} <= guards_registry.GUARDS
    assert all((folder / f"{name}.py").is_file() for name in guards_registry.GUARDS)
    assert {path.stem for path in folder.glob("*_guard.py")} <= guards_registry.GUARDS


def _kernel_floor_policy(tmp_path: Path, heading: bool) -> tuple[Doctrine, str]:
    from hooks.doctrine import slicer

    source = tmp_path / "floor.md"
    body = " ".join(f"word{number} remains required." for number in range(50))
    text = f"## Required floor\n\n{body}\n"
    _write(source, text + ("\n## Other section\n\nOther words.\n" if heading else ""))
    entry = KernelEntry("shared/floor", "", source, "Required floor" if heading else "")
    floor = slicer.kernel_text(entry)
    section = Section("Keep the full floor.", (), (), {}, id=entry.id, text=floor, path=source)
    return Doctrine(sections={entry.id: section}, kernel={entry.id: entry}), floor


@pytest.mark.feature("engineer-disclosure-rollout")
@pytest.mark.parametrize("heading", [False, True])
def test_kernel_source_is_retained_without_a_false_duplicate(tmp_path: Path, heading: bool) -> None:
    policy, floor = _kernel_floor_policy(tmp_path, heading)
    built = gate.Compiled({"kernel": floor}, {"shared/floor": floor})
    assert not [item for item in gate.check(policy, [], built) if item.kind == "duplicate"]


@pytest.mark.feature("engineer-disclosure-rollout")
@pytest.mark.parametrize("plant", ["changed", "role", "unnamed", "twice", "partial"])
@pytest.mark.parametrize("heading", [False, True])
def test_whole_kernel_sources_do_not_hide_changed_or_additional_copies(
    tmp_path: Path, heading: bool, plant: str
) -> None:
    policy, floor = _kernel_floor_policy(tmp_path, heading)
    outputs = {"kernel": floor}
    if plant == "changed":
        outputs["kernel"] = floor.replace("word25", "altered")
    elif plant == "role":
        outputs["role"] = floor
    elif plant == "unnamed":
        policy = Doctrine(sections=policy.sections)
    elif plant == "twice":
        outputs["kernel"] += "\n" + floor
    else:
        outputs["kernel"] += "\n" + floor[:500]
    built = gate.Compiled(outputs, {"shared/floor": floor})
    assert any(item.kind == "duplicate" for item in gate.check(policy, [], built))


@pytest.mark.feature("engineer-disclosure-rollout")
@pytest.mark.parametrize("output", ["kernel", "role", "trigger"])
def test_short_whole_kernel_floors_still_refuse_an_additional_loaded_copy(tmp_path: Path, output: str) -> None:
    from dataclasses import replace

    from hooks.doctrine import slicer

    policy, _ = _kernel_floor_policy(tmp_path, False)
    entry = policy.kernel["shared/floor"]
    assert entry.path is not None
    entry.path.write_text("## Required floor\n\nNever expose credentials.\n")
    floor = slicer.kernel_text(entry)
    policy = replace(policy, sections={"shared/floor": replace(policy.sections["shared/floor"], text=floor)})
    outputs = {"kernel": floor}
    outputs[output] = outputs.get(output, "") + "\n" + floor
    built = gate.Compiled(outputs, {"shared/floor": floor})
    assert any(item.kind == "duplicate" for item in gate.check(policy, [], built))
