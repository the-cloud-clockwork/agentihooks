import re
from importlib import import_module
from pathlib import Path

import pytest

from hooks import config
from scripts.profiles import doctrine

FIXTURE = Path(__file__).parent / "fixtures" / "headings.md"
MANIFESTOS = Path(__file__).resolve().parents[2] / "profiles" / "package" / "manifestos"


@pytest.mark.feature("doctrine-numbered-slicer")
def test_existing_sections_preserve_preamble_fences_and_unnumbered_headings() -> None:
    body = config.manifesto_body(FIXTURE)
    parts = doctrine._numbered(body)
    assert "".join(text for _, _, text in parts) == body
    assert parts[0][0] == "preamble"
    assert "99" not in {number for number, _, _ in parts}
    assert "Forbidden body belongs to worktrees." in next(text for number, _, text in parts if number == "3.1")


@pytest.mark.feature("doctrine-numbered-slicer")
def test_sections_recognize_both_heading_styles_and_strip_front_matter() -> None:
    slicer = import_module("hooks.doctrine.slicer")
    parts = slicer.sections(FIXTURE.read_text())
    assert [part.number for part in parts] == ["3", "3.1", "4", "4.1", "7.5"]
    assert next(part.title for part in parts if part.number == "4.1") == "Release dance"
    assert "roles:" not in "".join(part.text for part in parts)
    assert "Forbidden body belongs to the release dance." in slicer.slice(FIXTURE.read_text(), "4.1", 0)
    assert "Image body." not in slicer.slice(FIXTURE.read_text(), "4.1", 0)


@pytest.mark.feature("doctrine-numbered-slicer")
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_manifesto_body_normalizes_paths_and_preserves_explicit_text(tmp_path: Path, newline: str) -> None:
    text = FIXTURE.read_text().replace("\n", newline)
    path = tmp_path / "manifesto.md"
    path.write_bytes(text.encode())
    expected = config.manifesto_body(FIXTURE)
    assert config.manifesto_body(path) == expected
    assert config.manifesto_body(text=text) == expected.replace("\n", newline)
    assert config.manifesto_body(text="## 1 Heading\nBody\n") == "## 1 Heading\nBody\n"
    with pytest.raises(TypeError):
        config.manifesto_body()


@pytest.mark.feature("doctrine-numbered-slicer")
def test_slice_depth_selects_numeric_children_at_either_heading_level() -> None:
    slicer = import_module("hooks.doctrine.slicer")
    text = FIXTURE.read_text()
    assert slicer.slice(text, "3", 0) == "## 3. Branch model\nParent body.\n\n"
    assert "Worktree body." in slicer.slice(text, "3", 1)
    assert "Forbidden body belongs to worktrees." in slicer.slice(text, "3", 1)
    assert "Discipline body." not in slicer.slice(text, "3", 1)
    assert "Release body." not in slicer.slice(text, "4", 0)
    assert "Release body." in slicer.slice(text, "4", 1)
    assert slicer.slice(text, "4") == slicer.slice(text, "4", 1)
    with pytest.raises(KeyError):
        slicer.slice(text, "404", 0)
    with pytest.raises(ValueError):
        slicer.slice(text, "4", -1)


@pytest.mark.feature("doctrine-numbered-slicer")
def test_catalogue_exposes_three_hash_citations_and_reconstructs_the_body() -> None:
    layers = doctrine.Layers({}, [], {}, [FIXTURE], {}, [])
    docs, aliases = doctrine.catalogue(layers)
    wanted = doctrine.resolve("CI Manifesto §4.1", {doc.id: doc.group for doc in docs}, aliases)
    doc = next(doc for doc in docs if doc.id == wanted)
    assert doc.id == "headings#4.1"
    assert doc.description == "4.1 Release dance"
    assert doc.text.startswith("### 4.1 Release dance")
    assert "".join(doc.text for doc in docs) == config.manifesto_body(FIXTURE)


@pytest.mark.parametrize("name", ["CI-MANIFESTO.md", "DEVELOPMENT-MANIFESTO.md"])
@pytest.mark.feature("doctrine-numbered-slicer")
def test_manifesto_numbers_equal_the_bundle_role_profile_parser(name: str) -> None:
    slicer = import_module("hooks.doctrine.slicer")
    path = MANIFESTOS / name
    text = path.read_text()
    expected = set(re.findall(r"^#{2,3} (\d+(?:\.\d+)?)\.?\s", text, re.M))
    parts = slicer.sections(text)
    assert {part.number for part in parts} == expected
    assert {number for number, _, _ in doctrine._numbered(config.manifesto_body(path))} - {"preamble"} == expected
    for number in expected:
        assert re.match(rf"^#{{2,3}} {re.escape(number)}\.?\s", slicer.slice(text, number, 0))
