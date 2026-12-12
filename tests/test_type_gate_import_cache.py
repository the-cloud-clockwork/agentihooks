import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from scripts import type_gate

pytestmark = pytest.mark.unit


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    head = tmp_path / "head"
    for path, source in {
        "hooks/lib.py": "",
        "hooks/user.py": "from .lib import size\n",
        "hooks/far.py": "import hooks.user\n",
        "hooks/pkg/__init__.py": "from ..lib import size\n",
        "hooks/pkg/sibling.py": "",
        "hooks/pkg/mod.py": "from . import sibling\n",
        "hooks/alt/mod.py": "from . import sibling\n",
        "hooks/loop_a.py": "from hooks import loop_b, lib\n",
        "hooks/loop_b.py": "from hooks import loop_a\n",
        "hooks/broken.py": "def (\n",
        "tests/stub.pyi": "from hooks.lib import size\n",
    }.items():
        target = head / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
    return head


@pytest.fixture
def parsed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    original = type_gate.imported

    def observe(path: str, source: bytes) -> set[str]:
        calls.append(path)
        return original(path, source)

    monkeypatch.setattr(type_gate, "imported", observe)
    return calls


@pytest.mark.feature("prepush-import-parse-cache")
@pytest.mark.parametrize("transitive", [False, True])
def test_importer_sets_are_identical_with_and_without_cached_parses(tree: Path, transitive: bool) -> None:
    files = type_gate.sources(tree)
    expected = {"hooks/user.py", "hooks/pkg/__init__.py", "hooks/loop_a.py", "tests/stub.pyi"}
    if transitive:
        expected |= {"hooks/far.py", "hooks/loop_b.py", "hooks/pkg/mod.py"}
    cold = json.dumps(sorted(type_gate.importers(tree, files, {"hooks.lib"}, transitive))).encode()
    warm = json.dumps(sorted(type_gate.importers(tree, files, {"hooks.lib"}, transitive))).encode()
    assert cold == warm == json.dumps(sorted(expected)).encode()
    assert type_gate.importers(tree, files, {"hooks.pkg.sibling"}, False) == {"hooks/pkg/mod.py"}
    assert type_gate.importers(tree, files, {"hooks"}, False) == {
        "hooks/alt/mod.py",
        "hooks/far.py",
        "hooks/loop_a.py",
        "hooks/loop_b.py",
        "hooks/pkg/__init__.py",
        "hooks/pkg/mod.py",
        "hooks/user.py",
        "tests/stub.pyi",
    }


@pytest.mark.feature("prepush-import-parse-cache")
def test_unchanged_tree_reparses_no_sources(tree: Path, parsed: list[str]) -> None:
    files = type_gate.sources(tree)
    type_gate.importers(tree, files, {"hooks.lib"})
    assert parsed == files
    parsed.clear()
    type_gate.importers(tree, files, {"hooks.lib"})
    assert parsed == []


@pytest.mark.feature("prepush-import-parse-cache")
def test_changed_content_reparses_only_its_source_despite_unchanged_metadata(tree: Path, parsed: list[str]) -> None:
    files = type_gate.sources(tree)
    type_gate.importers(tree, files, {"hooks.lib"}, False)
    parsed.clear()
    changed = tree / "hooks/user.py"
    before = changed.stat()
    changed.write_text("from .far import size\n")
    os.utime(changed, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert changed.stat().st_size == before.st_size
    assert "hooks/user.py" not in type_gate.importers(tree, files, {"hooks.lib"}, False)
    assert parsed == ["hooks/user.py"]
    assert "hooks/user.py" in type_gate.importers(tree, files, {"hooks.far"}, False)


@pytest.mark.feature("prepush-import-parse-cache")
def test_cached_imports_survive_a_new_selector_process(tree: Path) -> None:
    program = """
import json
import sys
from pathlib import Path
from scripts import type_gate
calls = []
original = type_gate.imported
def observe(path, source):
    calls.append(path)
    return original(path, source)
type_gate.imported = observe
head = Path(sys.argv[1])
found = type_gate.importers(head, type_gate.sources(head), {"hooks.lib"})
print(json.dumps({"parsed": calls, "found": sorted(found)}))
"""
    command = [sys.executable, "-c", program, str(tree)]
    cold = json.loads(subprocess.check_output(command, cwd=Path(__file__).resolve().parents[1], text=True))
    warm = json.loads(subprocess.check_output(command, cwd=Path(__file__).resolve().parents[1], text=True))
    assert cold["parsed"] == type_gate.sources(tree)
    assert warm["found"] == cold["found"]
    assert warm["parsed"] == []


@pytest.mark.feature("prepush-import-parse-cache")
def test_deleted_sources_leave_the_cached_importer_set(tree: Path, parsed: list[str]) -> None:
    type_gate.importers(tree, type_gate.sources(tree), {"hooks.lib"}, False)
    (tree / "hooks/user.py").unlink()
    parsed.clear()
    assert "hooks/user.py" not in type_gate.importers(tree, type_gate.sources(tree), {"hooks.lib"}, False)
    assert parsed == []


@pytest.mark.feature("prepush-import-parse-cache")
@pytest.mark.parametrize("content", ["{", "[]", '{"hooks/user.py": null}'])
def test_corrupt_cache_reparses_without_changing_importers(
    tree: Path, parsed: list[str], monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    files = type_gate.sources(tree)
    expected = type_gate.importers(tree, files, {"hooks.lib"})
    for cache in Path(os.environ["XDG_CACHE_HOME"]).rglob("*.json"):
        cache.write_text(content)
    parsed.clear()
    assert type_gate.importers(tree, files, {"hooks.lib"}) == expected
    assert parsed == files


@pytest.mark.feature("prepush-import-parse-cache")
def test_unwritable_cache_keeps_uncached_selection(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("")
    monkeypatch.setenv("XDG_CACHE_HOME", str(blocked))
    assert type_gate.importers(tree, type_gate.sources(tree), {"hooks.pkg.sibling"}, False) == {"hooks/pkg/mod.py"}


@pytest.mark.feature("prepush-import-parse-cache")
def test_a_second_checkout_of_the_same_tree_reparses_no_sources(tree: Path, tmp_path: Path, parsed: list[str]) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(tree, copy)
    expected = type_gate.importers(tree, type_gate.sources(tree), {"hooks.lib"})
    parsed.clear()
    assert type_gate.importers(copy, type_gate.sources(copy), {"hooks.lib"}) == expected
    assert parsed == []
    cache = Path(os.environ["XDG_CACHE_HOME"])
    assert [path for path in cache.rglob("*") if path.is_file()] == [cache / "agentihooks/type-imports/imports.json"]


@pytest.mark.feature("prepush-import-parse-cache")
def test_alternating_checkouts_reparse_only_the_sources_they_differ_in(
    tree: Path, tmp_path: Path, parsed: list[str]
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(tree, copy)
    (copy / "hooks/user.py").write_text("from .far import size\n")
    (copy / "hooks/extra.py").write_text("import hooks.lib\n")
    type_gate.importers(tree, type_gate.sources(tree), {"hooks.lib"}, False)
    parsed.clear()
    assert type_gate.importers(copy, type_gate.sources(copy), {"hooks.lib"}, False) == {
        "hooks/extra.py",
        "hooks/pkg/__init__.py",
        "hooks/loop_a.py",
        "tests/stub.pyi",
    }
    assert sorted(parsed) == ["hooks/extra.py", "hooks/user.py"]
    parsed.clear()
    assert "hooks/user.py" in type_gate.importers(tree, type_gate.sources(tree), {"hooks.lib"}, False)
    assert parsed == ["hooks/user.py"]


@pytest.mark.feature("prepush-import-parse-cache")
def test_default_cache_is_one_file_in_an_existing_user_cache_folder(
    tree: Path, parsed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = Path.home() / ".cache"
    folder = cache / "agentihooks/type-imports"
    folder.mkdir(parents=True)
    monkeypatch.delenv("XDG_CACHE_HOME")
    files = type_gate.sources(tree)
    type_gate.importers(tree, files, {"hooks.lib"})
    parsed.clear()
    type_gate.importers(tree, files, {"hooks.lib"})
    assert parsed == []
    assert [path for path in cache.rglob("*") if path.is_file()] == [folder / "imports.json"]


@pytest.mark.feature("prepush-import-parse-cache")
def test_selection_without_a_cache_override_caches_only_inside_the_isolated_home(tmp_path: Path) -> None:
    head = tmp_path / "head"
    (head / "hooks").mkdir(parents=True)
    (head / "hooks/lib.py").write_text("")
    (head / "hooks/user.py").write_text("from .lib import size\n")
    cache = Path.home() / ".cache"
    assert os.environ.get("XDG_CACHE_HOME") == str(cache)
    assert type_gate.importers(head, type_gate.sources(head), {"hooks.lib"}) == {"hooks/user.py"}
    assert (cache / "agentihooks/type-imports/imports.json").is_file()


@pytest.mark.feature("prepush-import-parse-cache")
def test_cache_writes_stay_inside_the_cache_folder(
    tree: Path, tmp_path: Path, parsed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("")
    monkeypatch.setattr(tempfile, "tempdir", str(blocked))
    files = type_gate.sources(tree)
    type_gate.importers(tree, files, {"hooks.lib"})
    parsed.clear()
    type_gate.importers(tree, files, {"hooks.lib"})
    assert parsed == []
    cache = Path(os.environ["XDG_CACHE_HOME"])
    assert sorted(cache.rglob("*")) == [
        cache / "agentihooks",
        cache / "agentihooks/type-imports",
        cache / "agentihooks/type-imports/imports.json",
    ]


@pytest.mark.feature("prepush-import-parse-cache")
def test_a_changed_grader_reparses_every_source_once(
    tree: Path, tmp_path: Path, parsed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    files = type_gate.sources(tree)
    type_gate.importers(tree, files, {"hooks.lib"})
    grader = tmp_path / "type_gate.py"
    grader.write_bytes(Path(type_gate.__file__).read_bytes() + b"\n")
    monkeypatch.setattr(type_gate, "__file__", str(grader))
    parsed.clear()
    type_gate.importers(tree, files, {"hooks.lib"})
    assert parsed == files
    parsed.clear()
    type_gate.importers(tree, files, {"hooks.lib"})
    assert parsed == []


@pytest.mark.feature("prepush-import-parse-cache")
def test_another_python_version_reparses_every_source_once(
    tree: Path, parsed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    files = type_gate.sources(tree)
    type_gate.importers(tree, files, {"hooks.lib"})
    monkeypatch.setattr(type_gate.sys, "version", f"{sys.version} other")
    parsed.clear()
    type_gate.importers(tree, files, {"hooks.lib"})
    assert parsed == files
    parsed.clear()
    type_gate.importers(tree, files, {"hooks.lib"})
    assert parsed == []


@pytest.mark.feature("prepush-import-parse-cache")
@pytest.mark.parametrize("shape", ["null", "number", "list", "stale"])
def test_malformed_cached_entry_reparses_only_its_source(tree: Path, parsed: list[str], shape: str) -> None:
    files = type_gate.sources(tree)
    expected = type_gate.importers(tree, files, {"hooks.lib"})
    digest = hashlib.sha256((tree / "hooks/user.py").read_bytes()).hexdigest()
    entry = {"null": None, "number": 5, "list": [digest, ["hooks.far"]], "stale": f"{'0' * 64}\0hooks.far"}[shape]
    (cache,) = Path(os.environ["XDG_CACHE_HOME"]).rglob("*.json")
    document = json.loads(cache.read_text())
    document["sources"]["hooks/user.py"] = entry
    cache.write_text(json.dumps(document))
    parsed.clear()
    assert type_gate.importers(tree, files, {"hooks.lib"}) == expected
    assert parsed == ["hooks/user.py"]


@pytest.mark.feature("prepush-import-parse-cache")
def test_cached_sources_that_are_not_a_mapping_reparse_every_source(tree: Path, parsed: list[str]) -> None:
    files = type_gate.sources(tree)
    expected = type_gate.importers(tree, files, {"hooks.lib"})
    (cache,) = Path(os.environ["XDG_CACHE_HOME"]).rglob("*.json")
    document = json.loads(cache.read_text())
    document["sources"] = []
    cache.write_text(json.dumps(document))
    parsed.clear()
    assert type_gate.importers(tree, files, {"hooks.lib"}) == expected
    assert parsed == files
