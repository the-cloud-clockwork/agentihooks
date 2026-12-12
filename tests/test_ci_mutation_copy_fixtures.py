import ast
import tomllib
from pathlib import Path

import pytest

from scripts.ci_mutation.runner import fixture_literals, prepare_workspace


@pytest.mark.feature("mutation-copy-fixtures")
@pytest.mark.parametrize("operation", ["copyfile", "copy", "copy2", "copytree"])
def test_workspace_keeps_the_source_of_selected_shutil_copies(tmp_path: Path, operation: str) -> None:
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    source = "deploy/fixtures" if operation == "copytree" else "deploy/source.template"
    fixture = f"{source}/source.template" if operation == "copytree" else source
    resource = root / fixture
    resource.parent.mkdir(parents=True)
    resource.write_text("selected template")
    (root / "deploy/unselected.template").write_text("unselected")
    (root / "generated").mkdir()
    (root / "generated/destination.template").write_text("destination")
    (root / "tests/test_copy.py").write_text(
        "import shutil\n"
        "from pathlib import Path\n"
        "ROOT = Path(__file__).resolve().parents[1]\n"
        "def test_copy() -> None:\n"
        f"    shutil.{operation}(ROOT / {source!r}, ROOT / 'generated/destination.template')\n"
    )
    work = tmp_path / "work"
    work.mkdir()
    prepare_workspace(root, work, ["hooks/sample.py"], ["tests/test_copy.py"])
    config = tomllib.loads((work / "pyproject.toml").read_text())["tool"]["mutmut"]
    assert (work / fixture).read_text() == "selected template"
    assert "deploy/" in config["also_copy"]
    assert "generated/" not in config["also_copy"]
    assert not (work / "deploy/unselected.template").exists()
    assert not (work / "generated/destination.template").exists()


@pytest.mark.feature("mutation-copy-fixtures")
@pytest.mark.parametrize("operation", ["copyfile", "copy", "copy2", "copytree"])
def test_copy_fixture_discovery_reads_only_the_source_and_accepts_no_source(operation: str) -> None:
    node = ast.parse(
        f"shutil.{operation}('deploy/source.template', 'generated/destination.template')\nshutil.{operation}()\n"
    )
    assert fixture_literals(node) == ["deploy/source.template"]
