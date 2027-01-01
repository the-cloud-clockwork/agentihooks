from pathlib import Path

import pytest

from hooks.doctrine import gate
from hooks.doctrine.layers import Layer
from hooks.doctrine.loader import load
from hooks.doctrine.schema import DoctrineError

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
CI_SECTIONS = tuple(f"ci.{number}" for number in ("2", "2.1", "3", "3.1", "4", "4.1", "5", "7.5", "8", "12", "12.1"))


def _world(tmp_path: Path, document: str, numbers: tuple[str, ...]) -> list[Layer]:
    manifesto = tmp_path / "manifestos" / f"{document}.md"
    manifesto.parent.mkdir()
    manifesto.write_text("# Rules\n\n## 2. First\n\nOne.\n\n## 2.1 Second\n\nTwo.\n")
    sections = "".join(f"  {document}.{number}: {{document: {document}}}\n" for number in numbers)
    (tmp_path / "doctrine.yaml").write_text(
        f"version: 1\ndocuments:\n  {document}: {{path: manifestos/{document}.md}}\n"
        + (f"sections:\n{sections}" if sections else "")
    )
    return [Layer("bundle", tmp_path)]


@pytest.mark.parametrize("document", ["ci", "dev", "delivery"])
@pytest.mark.feature("doctrine-document-coverage")
def test_a_document_with_every_section_covered_has_no_coverage_finding(tmp_path: Path, document: str) -> None:
    layers = _world(tmp_path, document, ("2", "2.1"))
    assert gate.check(load(layers), layers) == []


@pytest.mark.parametrize(("document", "soft"), [("ci", False), ("dev", True), ("delivery", True)])
@pytest.mark.feature("doctrine-document-coverage")
def test_an_uncovered_document_section_is_reported_at_its_severity(tmp_path: Path, document: str, soft: bool) -> None:
    layers = _world(tmp_path, document, ("2",))
    findings = [finding for finding in gate.check(load(layers), layers) if finding.kind == "coverage"]
    assert [(finding.where, finding.soft) for finding in findings] == [(f"{document}.2.1", soft)]
    assert "Second" in findings[0].message


@pytest.mark.feature("doctrine-document-coverage")
def test_an_absent_document_does_not_create_coverage_findings(tmp_path: Path) -> None:
    (tmp_path / "doctrine.yaml").write_text("version: 1\n")
    layers = [Layer("bundle", tmp_path)]
    assert gate.check(load(layers), layers) == []


@pytest.mark.feature("doctrine-document-coverage")
def test_a_legacy_document_without_explicit_sections_keeps_its_behavior(tmp_path: Path) -> None:
    _world(tmp_path, "ci", ())
    layers = [Layer("package", tmp_path)]
    assert gate.check(load(layers), layers) == []


@pytest.mark.feature("doctrine-document-coverage")
def test_a_bundle_without_any_ci_sections_has_hard_coverage_findings(tmp_path: Path) -> None:
    layers = _world(tmp_path, "ci", ())
    findings = [finding for finding in gate.check(load(layers), layers) if finding.kind == "coverage"]
    assert [(finding.where, finding.soft) for finding in findings] == [("ci.2", False), ("ci.2.1", False)]


@pytest.mark.feature("doctrine-document-coverage")
def test_the_package_declares_the_existing_delivery_document() -> None:
    package = Path(__file__).resolve().parents[2] / "profiles" / "package"
    doctrine = load([Layer("package", package)])
    assert doctrine.documents["delivery"].path == package / "manifestos" / "DELIVERY-REQUIREMENTS-MANIFESTO.md"


def _own_bundle(tmp_path: Path, doctrine: str) -> list[Layer]:
    (tmp_path / "doctrine.yaml").write_text(f"version: 1\n{doctrine}")
    return [Layer("package", PACKAGE), Layer("bundle", tmp_path)]


def _ci_coverage(layers: list[Layer]) -> list[tuple[str, bool]]:
    found = gate.check(load(layers), layers)
    return [(row.where, row.soft) for row in found if row.kind == "coverage" and row.where.startswith("ci.")]


@pytest.mark.feature("doctrine-document-coverage")
def test_a_bundle_that_describes_no_packaged_ci_section_has_eleven_notes_and_no_fault(tmp_path: Path) -> None:
    layers = _own_bundle(tmp_path, "")
    assert _ci_coverage(layers) == [(key, True) for key in CI_SECTIONS]
    assert [row for row in gate.check(load(layers), layers) if not row.soft] == []


@pytest.mark.feature("doctrine-document-coverage")
@pytest.mark.parametrize(
    "entry",
    ["sections:\n  ci.2: {}\n", "sections:\n  ci.2: {document: ci}\n", "rules:\n  ci.2: {digest: Fix in code.}\n"],
)
def test_a_bundle_that_describes_one_packaged_ci_section_is_asked_for_every_other(tmp_path: Path, entry: str) -> None:
    layers = _own_bundle(tmp_path, entry)
    assert _ci_coverage(layers) == [(key, False) for key in CI_SECTIONS if key != "ci.2"]


@pytest.mark.feature("doctrine-document-coverage")
def test_a_bundle_with_a_ci_entry_no_heading_holds_is_refused(tmp_path: Path) -> None:
    layers = _own_bundle(tmp_path, "sections:\n  ci.99: {}\n")
    found = [(row.kind, row.where) for row in gate.check(load(layers), layers) if not row.soft]
    assert ("heading", "ci.99") in found


@pytest.mark.feature("doctrine-document-coverage")
def test_a_bundle_that_names_a_missing_document_is_refused(tmp_path: Path) -> None:
    layers = _own_bundle(tmp_path, "documents:\n  house: {path: manifestos/HOUSE.md}\n")
    with pytest.raises(DoctrineError, match="HOUSE"):
        load(layers)
