"""The dependency recorder names the files under tests that each test module loads."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def loads(root: Path, files: dict[str, str], *options: str) -> dict[str, set[str]]:
    """Run the test modules among ``files`` in one nested session under the recorder and return, by test module, the
    helpers named ``kit`` or ``conftest`` its tests loaded."""
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    out = root / "inputs"
    modules = [name for name in files if Path(name).name.startswith("test_")]
    plugins = ["-p", "suite.dep_inputs", "-p", "no:cacheprovider"]
    (root / "suite").mkdir()
    for name in ("dep_inputs", "dep_child", "dep_git"):
        text = (ROOT / "tests" / f"{name}.py").read_text().replace("from tests.dep_", "from suite.dep_")
        (root / "suite" / f"{name}.py").write_text(text)
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *plugins, *options, *modules],
        cwd=root,
        env={**os.environ, "PYTHONPATH": f"{root}:{ROOT}", "DEP_INPUTS_DIR": str(out), "PYTEST_ADDOPTS": ""},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    found: dict[str, set[str]] = {}
    for report in out.glob("*.jsonl"):
        for row in map(json.loads, report.read_text().splitlines()):
            found.setdefault(row["test"].split("::")[0], set()).update(row.get("loaded", ()))
    return found


PACKAGE = {"tests/__init__.py": "", "tests/kit.py": "VALUE = 1\n", "tests/other_kit.py": "VALUE = 2\n"}


@pytest.mark.feature("changed-helper-reruns-its-loaders")
@pytest.mark.parametrize(
    "script",
    [
        "from tests import kit\ndef test_one():\n    assert kit.VALUE\n",
        "from tests.kit import VALUE\ndef test_one():\n    assert VALUE\n",
        "def test_one():\n    from tests.kit import VALUE\n    assert VALUE\n",
        "import importlib\ndef test_one():\n    assert importlib.import_module('tests.kit').VALUE\n",
        "import sys\nfrom tests import kit\ndel sys.modules['tests.kit']\ndef test_one():\n    assert kit.VALUE\n",
        "pytest_plugins = ['tests.kit']\ndef test_one():\n    pass\n",
    ],
    ids=["package", "name", "inside a test", "by a written name", "dropped again", "as a plugin"],
)
def test_a_test_module_names_the_helper_it_loads_and_no_other(tmp_path: Path, script: str) -> None:
    files = {**PACKAGE, "tests/test_a.py": script, "tests/test_b.py": "def test_two():\n    pass\n"}
    assert loads(tmp_path, files) == {
        "tests/test_a.py": {"tests/__init__.py", "tests/kit.py", "tests/test_a.py"},
        "tests/test_b.py": {"tests/__init__.py", "tests/test_b.py"},
    }


@pytest.mark.feature("changed-helper-reruns-its-loaders")
def test_a_helper_reached_through_a_helper_or_a_conftest_is_named(tmp_path: Path) -> None:
    files = {
        **PACKAGE,
        "tests/outer.py": "from tests.kit import VALUE\n",
        "tests/deep/__init__.py": "",
        "tests/deep/conftest.py": "from tests import other_kit\n",
        "tests/test_a.py": "from tests import outer\ndef test_one():\n    assert outer.VALUE\n",
        "tests/deep/test_b.py": "def test_two():\n    pass\n",
    }
    assert loads(tmp_path, files) == {
        "tests/test_a.py": {"tests/__init__.py", "tests/kit.py", "tests/outer.py", "tests/test_a.py"},
        "tests/deep/test_b.py": {
            "tests/__init__.py",
            "tests/deep/__init__.py",
            "tests/deep/conftest.py",
            "tests/deep/test_b.py",
            "tests/other_kit.py",
        },
    }


@pytest.mark.feature("changed-helper-reruns-its-loaders")
def test_a_helper_beside_a_test_module_without_a_package_is_named(tmp_path: Path) -> None:
    files = {
        "tests/loose/near.py": "VALUE = 1\n",
        "tests/loose/test_a.py": "import near\ndef test_one():\n    assert near.VALUE\n",
    }
    assert loads(tmp_path, files) == {"tests/loose/test_a.py": {"tests/loose/near.py", "tests/loose/test_a.py"}}


@pytest.mark.feature("changed-helper-reruns-its-loaders")
def test_a_helper_that_does_not_parse_is_named_and_does_not_end_the_session(tmp_path: Path) -> None:
    script = (
        "import pytest\ndef test_one():\n    with pytest.raises(SyntaxError):\n        from tests import broken\n"
        "        broken.VALUE\n"
    )
    files = {**PACKAGE, "tests/broken.py": "pytest_plugins = (\n", "tests/test_a.py": script}
    assert loads(tmp_path, files) == {"tests/test_a.py": {"tests/__init__.py", "tests/broken.py", "tests/test_a.py"}}


@pytest.mark.feature("changed-helper-reruns-its-loaders")
def test_a_plugin_of_the_command_line_counts_as_loaded_by_every_test_module(tmp_path: Path) -> None:
    files = {
        **PACKAGE,
        "tests/test_a.py": "def test_one():\n    pass\n",
        "tests/test_b.py": "def test_two():\n    pass\n",
    }
    found = loads(tmp_path, files, "-p", "tests.kit")
    assert {module: "tests/kit.py" in names for module, names in found.items()} == {
        "tests/test_a.py": True,
        "tests/test_b.py": True,
    }


@pytest.mark.feature("changed-helper-reruns-its-loaders")
@pytest.mark.parametrize("helper", ["tests/store_double.py", "tests/store_double_client.py"])
def test_store_helpers_are_loaded_only_by_store_consumers(tmp_path: Path, helper: str) -> None:
    from scripts import dep_manifest
    from tests.dep_inputs import DepInputs

    recorder = DepInputs(tmp_path, ROOT)
    plain = "tests/test_feature_map_churn.py"
    consumer = "tests/test_deps_pod_identity.py"
    loaded = {module: recorder.loads(module)[0] for module in (plain, consumer)}
    stand_ins = {"tests/store_double.py", "tests/store_double_client.py"}
    assert stand_ins.isdisjoint(loaded[plain]), loaded[plain]
    assert stand_ins.issubset(loaded[consumer]), loaded[consumer]
    manifest = {
        "version": 2,
        "commit": "c",
        "environment": "e",
        "units": [],
        "loaded": loaded,
        "tests": {f"{module}::test_it": {"units": [], "files": [], "escapes": False} for module in loaded},
    }
    before = (ROOT / helper).read_text()
    hit, cause = dep_manifest.invalidated(manifest, [(helper, before, before + "\n")])
    assert cause is None
    assert hit == {f"{consumer}::test_it"}
