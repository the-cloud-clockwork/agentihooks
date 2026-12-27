from pathlib import Path
from typing import Any

import pytest

from scripts import dep_manifest
from scripts.ci_lab import expand_tests, sources
from scripts.ci_lab.units import Unit
from scripts.ci_mutation import scope
from tests.ci_lab.test_expand_tests import ALPHA, FILES, MANIFEST, TOOLCHAIN

LOADED: dict[str, Any] = {**MANIFEST, "loading": ["scripts/alpha.py::first"]}
TREE = {path: text.encode() for path, text in FILES.items()}
MEASURED = {FILES["scripts/alpha.py"], FILES["hooks/beta.py"]}
EDITED = ALPHA.replace("return 1", "return 10")
CHANGED = {**TREE, "scripts/alpha.py": EDITED.encode()}
IMPORTING = {**TREE, "tests/test_alpha.py": b"from tests import helpers\n"}


def _units(tree: dict[str, bytes], folder: Path | None = None) -> tuple[Unit, ...]:
    with sources.kept_in(folder):
        return expand_tests.units(LOADED, tree, {}, {}, TOOLCHAIN)


@pytest.fixture
def hashed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    texts: list[str] = []
    read = dep_manifest.unit_hashes
    monkeypatch.setattr(dep_manifest, "unit_hashes", lambda source: texts.append(source) or read(source))
    return texts


@pytest.mark.feature("lab-source-hashes-kept")
def test_planning_reads_a_source_file_once_and_a_later_head_only_the_one_it_changed(
    tmp_path: Path, hashed: list[str]
) -> None:
    folder = tmp_path / "walks"
    first = _units(TREE, folder)
    assert sorted(hashed) == sorted(MEASURED)
    hashed.clear()
    assert _units(TREE, folder) == first
    assert hashed == []
    later = _units(CHANGED, folder)
    assert hashed == [EDITED]
    assert (first, later) == (_units(TREE), _units(CHANGED))
    assert first != later


@pytest.mark.feature("lab-source-hashes-kept")
def test_the_imports_of_a_test_are_read_once_for_each_text_and_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    packages: list[tuple[str, ...]] = []
    read = scope.imported_names

    def noted(text: str, package: tuple[str, ...]) -> frozenset[str]:
        packages.append(package)
        return read(text, package)

    monkeypatch.setattr(scope, "imported_names", noted)
    kept = sources.Sources(tmp_path)
    near = b"from . import near\n"
    assert kept.imports(near, ("tests",)) == sorted(read(near.decode(), ("tests",)))
    assert kept.imports(near, ("tests", "deep")) == sorted(read(near.decode(), ("tests", "deep")))
    kept.save()
    assert sources.Sources(tmp_path).imports(near, ("tests",)) == kept.imports(near, ("tests",))
    assert packages == [("tests",), ("tests", "deep")]
    assert _units(IMPORTING, tmp_path) == _units(IMPORTING) != _units(TREE)


@pytest.mark.feature("lab-source-hashes-kept")
@pytest.mark.parametrize(
    "broken", ["", "{", "null", "[1, 2]", '{"units": 1}', "[{}, []]", '[{"<module>": 1}, ["<module>"]]']
)
def test_a_broken_line_is_read_again(tmp_path: Path, hashed: list[str], broken: str) -> None:
    expected = _units(TREE, tmp_path)
    file = tmp_path / sources.SOURCES
    rows = [line.split(" ", 2) for line in file.read_text().splitlines()]
    file.write_text("".join(f"{name} {day} {broken}\n" for name, day, _ in rows))
    hashed.clear()
    assert _units(TREE, tmp_path) == expected
    assert sorted(hashed) == sorted(MEASURED)


@pytest.mark.feature("lab-source-hashes-kept")
def test_another_reader_reads_every_file_again(
    tmp_path: Path, hashed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _units(TREE, tmp_path)
    hashed.clear()
    code = tmp_path / "code.py"
    code.write_text("another = 1\n")
    monkeypatch.setattr(sources, "READERS", (code, *sources.READERS))
    _units(TREE, tmp_path)
    assert sorted(hashed) == sorted(MEASURED)


@pytest.mark.feature("lab-source-hashes-kept")
@pytest.mark.parametrize(("fault", "passes"), [("", True), ("content", False), ("nothing kept", False)])
def test_the_registered_check_fails_once_hashes_are_used_for_another_text_or_never_kept(
    monkeypatch: pytest.MonkeyPatch, fault: str, passes: bool
) -> None:
    from scripts.feature_checks import lab_kept_sources
    from scripts.swarm import fresh_proof

    def one_name(_kept: sources.Sources, kind: str, _content: bytes, package: tuple[str, ...]) -> str:
        return "-".join([kind, *package])

    if fault == "content":
        monkeypatch.setattr(sources.Sources, "_name", one_name)
    if fault == "nothing kept":
        monkeypatch.setattr(sources.Sources, "save", lambda _kept: None)
    assert fresh_proof.CHECKS["lab-kept-sources"] is lab_kept_sources.changed_source_read_again
    assert fresh_proof._observe("lab-kept-sources") is passes
