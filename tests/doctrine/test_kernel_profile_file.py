from dataclasses import replace
from pathlib import Path

import pytest

from hooks.doctrine import gate, loader
from hooks.doctrine.layers import Layer
from hooks.doctrine.schema import Doctrine, KernelEntry
from scripts.doctrine.compile import compile
from scripts.profiles import compiled


@pytest.fixture
def profile(tmp_path: Path) -> Path:
    root = tmp_path / "brain"
    root.mkdir()
    (root / "CLAUDE.md").write_text(
        "---\ncontract: brain\n---\n\n# Brain contract\n\n"
        + " ".join(f"contract{number}" for number in range(60))
        + "\n"
    )
    (root / "doctrine.yaml").write_text(
        "version: 1\nkernel:\n  brain/contract: {path: CLAUDE.md}\nsections:\n"
        "  brain/contract: {title: Brain contract, level: request, path: CLAUDE.md}\n"
    )
    return root


@pytest.mark.feature("doctrine-index-by-document")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_whole_profile_file_moves_from_role_to_kernel(profile: Path, harness: str) -> None:
    source = profile / "CLAUDE.md"
    text = source.read_text()
    roles: list[tuple[str, str | Path]] = [("engineer", "ENGINEER ROLE"), ("brain", source)]
    doctrine = loader.load([Layer("brain", profile)])
    before = compile(Doctrine(), roles, harness)
    result = compile(doctrine, roles, harness)

    assert text in result.kernel
    assert result.kernel.count(text) == 1
    assert text not in result.role
    assert result.role == "ENGINEER ROLE"
    assert len(before.role) - len(result.role) == len(text) + 2
    assert compile(doctrine, roles, harness) == result


@pytest.mark.feature("doctrine-index-by-document")
def test_profile_compilation_removes_only_the_kernel_owned_file(profile: Path, tmp_path: Path) -> None:
    engineer = tmp_path / "engineer"
    engineer.mkdir()
    (engineer / "CLAUDE.md").write_text("ENGINEER ROLE")
    dirs = [("engineer", engineer), ("brain", profile)]
    doctrine = loader.load([Layer("brain", profile)])
    before = compiled.build([compiled.Origin(profile / "CLAUDE.md", Doctrine())], dirs)
    result = compiled.build([compiled.Origin(profile / "CLAUDE.md", doctrine)], dirs)
    text = (profile / "CLAUDE.md").read_text()

    assert text in result.kernel
    assert result.kernel.count(text) == 1
    assert "contract0" not in result.role
    assert result.role == "<!-- profile: engineer -->\nENGINEER ROLE"
    assert len(before.role) - len(result.role) == len("<!-- profile: brain -->\n" + text.strip()) + 2


@pytest.mark.feature("doctrine-index-by-document")
@pytest.mark.parametrize("entry", [{"heading": "Brain contract"}, {"text": "INLINE FLOOR"}])
def test_partial_or_inline_kernel_entries_keep_the_profile_role(profile: Path, entry: dict[str, str]) -> None:
    source = profile / "CLAUDE.md"
    floor = KernelEntry("brain/contract", "", source)
    doctrine = Doctrine(kernel={floor.id: replace(floor, **entry)})

    assert source.read_text() in compile(doctrine, [("brain", source)], "claude").role


@pytest.mark.feature("doctrine-index-by-document")
@pytest.mark.parametrize("with_home", [False, True])
def test_a_kernel_owned_profile_is_not_a_duplicate_of_its_request(profile: Path, with_home: bool) -> None:
    layers = [Layer("brain", profile)]
    doctrine = loader.load(layers)
    home = None
    if with_home:
        result = compiled.build([compiled.Origin(profile / "CLAUDE.md", doctrine)], [("brain", profile)])
        home = gate.Compiled(
            {"kernel": result.kernel, "role": result.role},
            {"brain/contract": (profile / "CLAUDE.md").read_text()},
        )

    assert not [finding for finding in gate.check(doctrine, layers, home) if finding.kind == "duplicate"]


@pytest.mark.feature("doctrine-index-by-document")
def test_a_different_file_with_the_same_words_still_reports_a_duplicate(profile: Path) -> None:
    other = profile / "other.md"
    other.write_text((profile / "CLAUDE.md").read_text())
    sidecar = profile / "doctrine.yaml"
    sidecar.write_text(sidecar.read_text().replace("level: request, path: CLAUDE.md", "level: request, path: other.md"))
    layers = [Layer("brain", profile)]

    assert any(finding.kind == "duplicate" for finding in gate.check(loader.load(layers), layers))


@pytest.mark.feature("doctrine-index-by-document")
@pytest.mark.parametrize("output", ["role", "trigger"])
def test_kernel_ownership_does_not_hide_duplicates_in_other_outputs(profile: Path, output: str) -> None:
    layers = [Layer("brain", profile)]
    text = (profile / "CLAUDE.md").read_text()
    home = gate.Compiled({"kernel": text, output: text}, {"brain/contract": text})

    findings = [finding for finding in gate.check(loader.load(layers), layers, home) if finding.kind == "duplicate"]

    assert len(findings) == 1
    assert f"the {output} output" in findings[0].message
