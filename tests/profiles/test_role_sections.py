"""A profile's own numbered sections: kept on demand by a home with disclosure, whole in the start of any other home."""

from pathlib import Path

import pytest

from scripts.profiles.sidecar import DoctrineError
from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

SECTIONS = "## 1. Queue\n\nQUEUE MARKER\n\n## Old heading\n\nOLD MARKER\n\n## 2. Hives\n\nHIVE MARKER\n"
SIDECAR = """version: 1
documents:
  role.engineer:
    path: role-sections.md
    roles: [engineer]
sections:
  role.engineer.1:
    document: role.engineer
    title: Queue
    level: request
    digest: Before queue work, read the queue duties.
  role.engineer.2:
    document: role.engineer
    title: Hives
    level: request
    digest: Before hive work, read the hive duties.
"""
MANIFESTO_SIDECAR = """version: 1
documents:
  ci:
    path: manifestos/ANTON-CORE-CI-MANIFESTO.md
sections:
  ci.2.1:
    document: ci
    level: request
    digest: Fix in a worktree.
"""


@pytest.fixture
def split(doctrine_world: dict[str, Path]) -> dict[str, Path]:
    role = doctrine_world["roles"] / "engineer"
    _write(role / "role-sections.md", SECTIONS)
    _write(role / "doctrine.yaml", SIDECAR)
    return doctrine_world


def _render() -> Path:
    from scripts.profiles import render

    home = render.render_claude("engineer")
    assert home is not None
    return home


@pytest.mark.feature("role-texts-fit")
def test_a_disclosed_home_names_each_section_and_serves_it_whole(split: dict[str, Path]) -> None:
    from scripts.profiles import doctrine

    disclose(split["profiles"])
    home = _render()

    persona = (home / "CLAUDE.md").read_text()
    assert "- role.engineer.1 — Queue" in persona.splitlines()
    assert "- role.engineer.2 — Hives" in persona.splitlines()
    assert "QUEUE MARKER" not in persona
    first = "## 1. Queue\n\nQUEUE MARKER\n\n## Old heading\n\nOLD MARKER\n\n"
    assert doctrine.read(home, "role.engineer.1") == first
    assert doctrine.read(home, "doctrine://role.engineer.2") == "## 2. Hives\n\nHIVE MARKER\n"
    assert doctrine.read(home, "role.engineer") == SECTIONS
    kept = doctrine.record(home)["sidecar"]["sections"]["role.engineer.1"]
    assert kept["roles"] == ["engineer"]
    assert kept["digest"] == "Before queue work, read the queue duties."


@pytest.mark.feature("role-texts-fit")
@pytest.mark.parametrize("name", ["role.engineer.1", "doctrine://role.engineer/1", "doctrine://role.engineer.1"])
@pytest.mark.parametrize("depth", [None, 1])
def test_the_read_command_answers_a_section_as_the_tool_does(
    split: dict[str, Path], capsys: pytest.CaptureFixture[str], name: str, depth: int | None
) -> None:
    from hooks.mcp._library import LIBRARY
    from scripts.doctrine import cli
    from scripts.mcp_serving import doctrine as serving

    disclose(split["profiles"])
    home = _render()
    assert LIBRARY.home(home).source_texts is not None
    capsys.readouterr()

    assert cli.main(["read", name, "--home", str(home), *([] if depth is None else ["--depth", str(depth)])]) == 0
    assert capsys.readouterr().out == serving.render(LIBRARY.home(home), name, depth=depth or 0)[0]


@pytest.mark.feature("role-texts-fit")
def test_a_later_layer_replaces_a_section_of_the_same_id(split: dict[str, Path]) -> None:
    from scripts.profiles import doctrine

    bundled = split["profiles"] / "engineer"
    _write(bundled / "role-sections.md", SECTIONS.replace("QUEUE MARKER", "BUNDLE QUEUE MARKER"))
    _write(bundled / "doctrine.yaml", SIDECAR)
    disclose(split["profiles"])

    text = doctrine.read(_render(), "role.engineer.1")
    assert "\nBUNDLE QUEUE MARKER\n" in text
    assert "\nQUEUE MARKER\n" not in text


@pytest.mark.feature("role-texts-fit")
def test_a_home_without_disclosure_starts_with_the_sections(split: dict[str, Path]) -> None:
    persona = (_render() / "CLAUDE.md").read_text()

    assert persona.count(SECTIONS.strip()) == 1
    assert persona.index("PACKAGE ROLE MARKER") < persona.index("QUEUE MARKER")


@pytest.mark.feature("role-texts-fit")
@pytest.mark.parametrize("text", ["version: 2\n", "version: 1\nnewer: key\n", "version: 1\nsections: [\n"])
def test_a_doctrine_file_this_build_cannot_read_stops_no_start_without_disclosure(
    split: dict[str, Path], text: str, capfd: pytest.CaptureFixture[str]
) -> None:
    file = split["roles"] / "engineer" / "doctrine.yaml"
    _write(file, text)

    assert "PACKAGE ROLE MARKER" in (_render() / "CLAUDE.md").read_text()
    assert f"WARNING: {file}: " in capfd.readouterr().err


@pytest.mark.feature("role-texts-fit")
def test_the_file_of_the_sections_is_a_traced_source(split: dict[str, Path]) -> None:
    from scripts.profiles import sources

    files = sources.doctrine_files(split["bundle"], [("package:engineer", split["roles"] / "engineer")])

    assert files.count(split["roles"] / "engineer" / "role-sections.md") == 1


@pytest.mark.feature("role-texts-fit")
def test_a_section_without_its_heading_refuses_the_render_by_name(split: dict[str, Path]) -> None:
    _write(split["roles"] / "engineer" / "role-sections.md", "## 1. Queue\n\nQUEUE MARKER\n")
    disclose(split["profiles"])

    with pytest.raises(DoctrineError, match=r"role\.engineer\.2 names no heading of role-sections\.md"):
        _render()


@pytest.mark.feature("role-texts-fit")
def test_a_manifesto_document_adds_no_second_copy(split: dict[str, Path]) -> None:
    from scripts.profiles import doctrine

    _write(split["bundle"] / "doctrine.yaml", MANIFESTO_SIDECAR)
    _commit(split["bundle"], "sidecar")
    disclose(split["profiles"])

    ids = [row["id"] for row in doctrine.record(_render())["docs"]]
    assert ids.count("ANTON-CORE-CI-MANIFESTO#2.1") == 1
    assert "ci.2.1" not in ids
