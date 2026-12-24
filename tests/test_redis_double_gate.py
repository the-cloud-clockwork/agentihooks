"""Only the files in redis_double_allowed.txt load the Redis fake; every other test uses tests/store_double.py.

Each line of the list is a path, a colon and why the file still needs the fake. The list may only get shorter.
"""

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.feature("redis-fake-only-listed")
ROOT = Path(__file__).resolve().parent.parent
LIST = "tests/redis_double_allowed.txt"
FAKE = "fakeredis"
LOADS = re.compile(
    rf"\bimport\s+(?:\w+,\s*)*{FAKE}\b|\bfrom\s+{FAKE}[\w.]*\s+import\b"
    rf"|\b(?:import_module|importorskip|__import__)\(\s*[\"']{FAKE}\b"
)
RUNS_LUA = re.compile(r"\bScript\(|(?<!def )\bregister_script\(")


def loaders(root: Path) -> set[str]:
    """The Python files under tests that load the fake, in their own code or in a script they hold as text."""
    files = (path for path in (root / "tests").rglob("*.py") if LOADS.search(path.read_text(encoding="utf-8")))
    return {path.relative_to(root).as_posix() for path in files}


def listed(text: str) -> dict[str, str]:
    rows = (line.partition(":") for line in text.splitlines() if line)
    return {path: reason.strip() for path, _, reason in rows}


def problems(root: Path, base: str | None = None) -> list[str]:
    """What is wrong with the list of root, given the text the list had before."""
    allowed, found = listed((root / LIST).read_text(encoding="utf-8")), loaders(root)
    wrong = [f"{path} loads {FAKE}; use tests/store_double.py" for path in sorted(found - allowed.keys())]
    wrong += [f"{path} no longer loads {FAKE}; take it off {LIST}" for path in sorted(allowed.keys() - found)]
    wrong += [f"{path} is listed without a reason" for path, reason in allowed.items() if not reason]
    if base is not None and len(allowed) > len(before := listed(base)):
        wrong.append(f"{LIST} grew from {len(before)} to {len(allowed)}: {sorted(allowed.keys() - before.keys())}")
    return wrong


def _git(*args: str) -> str | None:
    found = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    return found.stdout.strip() if found.returncode == 0 else None


def test_only_listed_files_load_the_redis_fake() -> None:
    assert problems(ROOT) == []


def test_the_list_is_no_longer_than_on_the_base_revision() -> None:
    head, base = _git("rev-parse", "HEAD"), _git("merge-base", "origin/dev", "HEAD")
    if base in (None, head):
        base = _git("rev-parse", "HEAD^")
    if base is None:
        pytest.skip("this checkout holds no revision before HEAD")
    assert problems(ROOT, _git("show", f"{base}:{LIST}")) == []


def test_every_module_that_runs_lua_is_named_by_a_listed_proof() -> None:
    sources = (path for path in (ROOT / "scripts").rglob("*.py") if RUNS_LUA.search(path.read_text(encoding="utf-8")))
    modules = {path.relative_to(ROOT).as_posix() for path in sources}
    reasons = " ".join(listed((ROOT / LIST).read_text(encoding="utf-8")).values())
    assert modules
    assert sorted(module for module in modules if module not in reasons) == []


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_proof.py").write_text(f"import {FAKE}\n")
    (tmp_path / LIST).write_text("tests/test_proof.py: runs the Lua\n")
    assert problems(tmp_path) == []
    return tmp_path


@pytest.mark.parametrize(
    "source",
    [
        f"def test():\n    import {FAKE}\n",
        f"import redis, {FAKE}\n",
        f"from {FAKE} import FakeRedis\n",
        f"from {FAKE}._server import FakeServer\n",
        f'{FAKE} = importlib.import_module("{FAKE}")\n',
        f'SCRIPT = """\nimport {FAKE}\n"""\n',
    ],
)
def test_a_file_that_is_not_listed_is_named(tree: Path, source: str) -> None:
    (tree / "tests" / "test_new.py").write_text(source)
    assert problems(tree) == [f"tests/test_new.py loads {FAKE}; use tests/store_double.py"]


def test_a_file_that_only_names_the_fake_is_left_alone(tree: Path) -> None:
    (tree / "tests" / "test_new.py").write_text(f'"""Differs from {FAKE} in one way."""\nNAME = "{FAKE}"\n')
    assert problems(tree) == []


def test_a_listed_file_that_stopped_loading_the_fake_is_named(tree: Path) -> None:
    (tree / "tests" / "test_proof.py").write_text("import os\n")
    assert problems(tree) == [f"tests/test_proof.py no longer loads {FAKE}; take it off {LIST}"]


def test_a_longer_list_is_refused_and_a_renamed_entry_is_not(tree: Path) -> None:
    assert problems(tree, "tests/test_old_name.py: runs the Lua\n") == []
    assert problems(tree, "") == [f"{LIST} grew from 0 to 1: ['tests/test_proof.py']"]


def test_an_entry_without_a_reason_is_refused(tree: Path) -> None:
    (tree / LIST).write_text("tests/test_proof.py\n")
    assert problems(tree) == ["tests/test_proof.py is listed without a reason"]
