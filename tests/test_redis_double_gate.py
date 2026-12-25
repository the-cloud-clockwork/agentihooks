"""Tests run on tests/store_double.py. Only the files redis_double_allowed.txt names may load the Redis fake.

Each line of the list is a path and, after a colon, why it stays. The list never grows: a test that needs a store takes
StoreDouble, and a file that no longer loads the fake leaves the list.
"""

import ast
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIST = "tests/redis_double_allowed.txt"
FAKE = "fakeredis"
IN_A_SCRIPT = re.compile(rf"\b(?:import|from)\s+{FAKE}\b")
LUA = "redis.call("
NEVER_ON_REDIS = frozenset({"scripts/swarm/redis_wire.py"})
LISTED = """tests/test_kept.py: proves the backend
"""


def _imports(node: ast.AST) -> list[str]:
    """The modules a node loads, by a statement or by a call such as import_module."""
    if isinstance(node, ast.Import):
        return [name.name for name in node.names]
    if isinstance(node, ast.ImportFrom):
        return [node.module or ""]
    if isinstance(node, ast.Call):
        called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        return [str(arg.value) for arg in node.args[:1] if "import" in called and isinstance(arg, ast.Constant)]
    return []


def loads_the_fake(source: str) -> bool:
    """Whether a file imports the fake itself or holds a script that does."""
    if FAKE not in source:
        return False
    for node in ast.walk(ast.parse(source)):
        if any(name.partition(".")[0] == FAKE for name in _imports(node)):
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and IN_A_SCRIPT.search(node.value):
            return True
    return False


def entries(text: str) -> dict[str, str]:
    lines = [line.partition(":") for line in text.splitlines() if line]
    return {path: reason.strip() for path, _, reason in lines}


def _shown(root: Path, revision: str) -> str:
    """The list as revision holds it, nothing when it holds none."""
    found = subprocess.run(["git", "show", f"{revision}:{LIST}"], cwd=root, capture_output=True, text=True)
    if found.returncode == 0:
        return found.stdout
    assert not _said(root, "ls-tree", "--name-only", revision, "--", LIST), (
        f"this clone does not hold {LIST} at {revision}"
    )
    return ""


def _said(root: Path, *command: str) -> list[str]:
    return subprocess.run(["git", *command], cwd=root, capture_output=True, text=True).stdout.split()


def bases(root: Path) -> list[str]:
    """The revisions the list is held against: the base of a lab lease, where the branch left dev, and the commit before
    the last one that changed the list."""
    leased = [os.environ.get("CI_LAB_BASE", "")]
    changes = _said(root, "log", "-1", "--format=%H", "--", LIST)
    return [*filter(None, leased), *_said(root, "merge-base", "HEAD", "origin/dev"), *(f"{one}~1" for one in changes)]


def faults(root: Path) -> list[str]:
    listed = entries((root / LIST).read_text())
    loading = {
        path.relative_to(root).as_posix()
        for path in (root / "tests").rglob("*.py")
        if loads_the_fake(path.read_text(encoding="utf-8"))
    }
    found = [f"{path} loads {FAKE}; use StoreDouble of tests/store_double.py" for path in sorted(loading - {*listed})]
    found += [f"{path} no longer loads {FAKE}; take it off {LIST}" for path in sorted({*listed} - loading)]
    found += [f"{path} is listed with no reason" for path, reason in listed.items() if not reason]
    for base in bases(root):
        held = entries(_shown(root, base))
        if held and len(listed) > len(held):
            found.append(f"{LIST} grew from {len(held)} to {len(listed)} files since {base}")
    return found


@pytest.mark.feature("store-test-double")
def test_only_the_listed_files_load_the_redis_fake() -> None:
    found = faults(ROOT)
    assert not found, "\n".join(found)


@pytest.mark.feature("store-test-double")
def test_every_module_with_a_lua_script_has_a_listed_proof() -> None:
    proven = " ".join(entries((ROOT / LIST).read_text()).values())
    modules = {
        path.relative_to(ROOT).as_posix()
        for folder in ("scripts", "hooks")
        for path in (ROOT / folder).rglob("*.py")
        if LUA in path.read_text(encoding="utf-8")
    }
    missing = [module for module in sorted(modules - NEVER_ON_REDIS) if module not in proven]
    assert not missing, f"no file of {LIST} is named as the proof of the Lua in {missing}"


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("CI_LAB_BASE", raising=False)
    (tmp_path / "tests").mkdir()
    (tmp_path / LIST).write_text(LISTED)
    (tmp_path / "tests/test_kept.py").write_text(f"import {FAKE}\n")
    (tmp_path / "tests/test_text.py").write_text(f"GROUP = '{FAKE}'\n")
    _git(tmp_path, "init", "-q", "-b", "dev")
    _commit(tmp_path)
    return tmp_path


def _git(root: Path, *command: str) -> None:
    named = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run([*named, *command], cwd=root, check=True, capture_output=True)


def _commit(root: Path) -> None:
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "one")


@pytest.mark.feature("store-test-double")
@pytest.mark.parametrize(
    "source",
    [
        f"def test_one():\n    import {FAKE}\n",
        f"from {FAKE} import FakeRedis\n",
        f"from {FAKE}.aioredis import FakeRedis\n",
        f"import importlib\nimportlib.import_module('{FAKE}')\n",
        f"SCRIPT = 'import sys; import {FAKE}'\n",
        f"def script(name):\n    return f'import {FAKE}\\nprint({{name}})'\n",
    ],
)
def test_the_gate_prints_the_path_of_an_unlisted_file_that_loads_the_fake(tree: Path, source: str) -> None:
    assert faults(tree) == []
    (tree / "tests/inner").mkdir()
    (tree / "tests/inner/planted.py").write_text(source)
    assert faults(tree) == [f"tests/inner/planted.py loads {FAKE}; use StoreDouble of tests/store_double.py"]


@pytest.mark.feature("store-test-double")
def test_the_gate_refuses_a_stale_entry_and_one_with_no_reason(tree: Path) -> None:
    (tree / "tests/test_kept.py").write_text("import os\n")
    assert faults(tree) == [f"tests/test_kept.py no longer loads {FAKE}; take it off {LIST}"]
    (tree / "tests/test_kept.py").write_text(f"import {FAKE}\n")
    (tree / LIST).write_text("tests/test_kept.py:\n")
    assert "tests/test_kept.py is listed with no reason" in faults(tree)


@pytest.mark.feature("store-test-double")
@pytest.mark.parametrize("landed", [False, True], ids=["on its branch", "on dev"])
def test_the_gate_refuses_a_list_longer_than_its_base(tree: Path, landed: bool) -> None:
    _git(tree, "update-ref", "refs/remotes/origin/dev", "HEAD")
    (tree / "tests/test_more.py").write_text(f"import {FAKE}\n")
    (tree / LIST).write_text(LISTED + "tests/test_more.py: wants to stay\n")
    _commit(tree)
    if landed:
        _git(tree, "update-ref", "refs/remotes/origin/dev", "HEAD")
    assert faults(tree) and all(f"{LIST} grew from 1 to 2 files" in fault for fault in faults(tree))
    (tree / "tests/test_kept.py").unlink()
    (tree / LIST).write_text("tests/test_more.py: took its place\n")
    _commit(tree)
    assert faults(tree) == []


@pytest.mark.feature("mutation-stats-leave-out-old-file-contents")
def test_the_gate_fails_on_an_old_list_this_clone_does_not_hold(tree: Path) -> None:
    held = subprocess.run(["git", "rev-parse", f"HEAD:{LIST}"], cwd=tree, check=True, capture_output=True, text=True)
    blob = held.stdout.strip()
    _git(tree, "update-ref", "refs/remotes/origin/dev", "HEAD")
    (tree / ".git/objects" / blob[:2] / blob[2:]).unlink()
    with pytest.raises(AssertionError, match="does not hold"):
        faults(tree)
