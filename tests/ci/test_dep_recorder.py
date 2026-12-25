"""The dependency recorder skips the ledger server code digest reads and records the modules a child process imports."""

import json
import os
import py_compile
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIGESTS = (
    "from pathlib import Path\n"
    "from scripts.swarm_ledger import server_code\n"
    "server_code.code_digest((Path('code').resolve(),))\n"
    "server_code.file_digest(Path('code/page.py').resolve())\n"
    "Path('code/page.js').read_text()\n"
)


def recorded(root: Path, script: str) -> dict[str, list[str]]:
    """Run ``script`` as one test module in a nested session under the recorder and return each test's files."""
    (root / "test_sample.py").write_text(script)
    out = root / "inputs"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.dep_inputs", "-p", "no:cacheprovider", "test_sample.py"],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(ROOT), "DEP_INPUTS_DIR": str(out), "PYTEST_ADDOPTS": ""},
        check=True,
        capture_output=True,
    )
    lines = [json.loads(line) for report in out.glob("*.jsonl") for line in report.read_text().splitlines()]
    return {line["test"]: line["files"] for line in lines}


@pytest.mark.feature("dep-recorder-digest-reads")
def test_the_files_the_ledger_server_code_digests_open_are_not_test_inputs(tmp_path: Path) -> None:
    (tmp_path / "code").mkdir()
    for name in ("page.py", "page.js", "page.css", "page.html"):
        (tmp_path / "code" / name).write_text("value = 1\n")
    script = (
        "import subprocess, sys\n"
        f"DIGESTS = {DIGESTS!r}\n"
        "def test_digests():\n"
        "    exec(DIGESTS, {})\n"
        "def test_child_digests():\n"
        "    subprocess.run([sys.executable, '-c', DIGESTS], check=True)\n"
    )
    assert recorded(tmp_path, script) == {
        "test_sample.py::test_digests": ["code/page.js"],
        "test_sample.py::test_child_digests": ["code/page.js"],
    }


@pytest.mark.feature("dep-recorder-child-imports")
def test_a_test_lists_the_repository_modules_its_child_processes_import(tmp_path: Path) -> None:
    for name in ("sibling", "cached", "runner"):
        (tmp_path / f"{name}.py").write_text("VALUE = 1\n")
    (tmp_path / "fresh.py").write_text("import sibling\n")
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "dotted.py").write_text("VALUE = 1\n")
    py_compile.compile(str(tmp_path / "cached.py"), doraise=True)
    script = (
        "import subprocess, sys\n"
        "def test_fresh_import():\n"
        "    subprocess.run([sys.executable, '-c', 'import fresh'], env={}, check=True)\n"
        "def test_cached_import():\n"
        "    subprocess.run([sys.executable, '-c', 'import cached'], env={}, check=True)\n"
        "def test_module_run():\n"
        "    subprocess.run([sys.executable, '-m', 'runner'], env={}, check=True)\n"
        "def test_parent_path_import():\n"
        "    code = \"import sys; sys.path.insert(0, 'pkg/sub/..'); import dotted\"\n"
        "    subprocess.run([sys.executable, '-c', code], env={}, check=True)\n"
    )
    assert recorded(tmp_path, script) == {
        "test_sample.py::test_fresh_import": ["fresh.py", "sibling.py"],
        "test_sample.py::test_cached_import": ["cached.py"],
        "test_sample.py::test_module_run": ["runner.py"],
        "test_sample.py::test_parent_path_import": ["pkg/dotted.py"],
    }


@pytest.mark.feature("dep-recorder-hypothesis-cache")
def test_the_hypothesis_cache_read_while_tests_are_collected_is_no_input_of_any_test(tmp_path: Path) -> None:
    cache = tmp_path / ".hypothesis" / "constants"
    cache.mkdir(parents=True)
    (cache / "kept").write_text("x")
    (tmp_path / "data.txt").write_text("x")
    (tmp_path / "conftest.py").write_text(
        "from pathlib import Path\n"
        "def pytest_collection_modifyitems():\n"
        "    Path('data.txt').read_text()\n"
        "    Path('.hypothesis/constants/kept').read_text()\n"
        "    try:\n"
        "        Path('.hypothesis/constants/missed').read_text()\n"
        "    except FileNotFoundError:\n"
        "        pass\n"
    )
    script = "def test_first():\n    pass\ndef test_second():\n    pass\n"
    assert recorded(tmp_path, script) == {
        "test_sample.py::test_first": ["data.txt"],
        "test_sample.py::test_second": ["data.txt"],
    }
    [report] = (tmp_path / "inputs").glob("*.jsonl")
    assert [json.loads(line)["escapes"] for line in report.read_text().splitlines()] == [False, False]
