from pathlib import Path

import pytest

from hooks.doctrine import gate
from hooks.doctrine.layers import Layer
from hooks.doctrine.loader import load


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
