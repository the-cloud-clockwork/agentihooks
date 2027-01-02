"""The check before a push refuses a test file that loads the MCP SDK while tests are collected."""

import subprocess
import sys
from collections.abc import Callable
from importlib import import_module
from pathlib import Path

import pytest

from scripts import ci_prepush, collection_imports
from scripts.ci_prepush import sdk_tests
from tests.test_ci_prepush import _commit, _git, repo

__all__ = ["repo"]

STEP = "test files that load the MCP SDK"
MODULE = "scripts.ci_prepush.sdk_tests"
CHECK = "scripts/ci_prepush/sdk_tests.py"
PLANTED = "tests/new/test_reads.py"
AT_TOP = "from scripts.served import reads\n\n\ndef test_reads():\n    assert reads\n"
GROUP = f"@pytest.mark.{collection_imports.SDK_GROUP}\n"
INSIDE = "import pytest\n\n\n{}def test_reads():\n    from scripts.served import reads\n\n    assert reads\n"
SERVED = {
    "scripts/served.py": "from scripts.kit import tool\n\nreads = tool\n",
    "scripts/kit.py": "import mcp as tool\n",
}
REPAIR = f"import it inside the test and mark the test with @pytest.mark.{collection_imports.SDK_GROUP}"
Execute = Callable[[list[str], Path, dict[str, str]], subprocess.CompletedProcess[str]]


@pytest.fixture
def checked(repo: Path) -> Path:
    """A base that holds the check, a module of ours that loads the SDK and one that does not."""
    _commit(repo, {CHECK: "", **SERVED, "scripts/plain.py": "VALUE = 1\n"}, "checked")
    _git(repo, "branch", "-f", "base")
    return repo


@pytest.fixture
def only_sdk(monkeypatch: pytest.MonkeyPatch) -> Execute:
    """Run the step in this process, from the repository root, and take every other step as green."""

    def execute(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if command[2] != MODULE:
            return subprocess.CompletedProcess(command, 0)
        monkeypatch.chdir(cwd)
        return subprocess.CompletedProcess(command, import_module(command[2]).main(command[3:]))

    return execute


def _command(root: Path, grade: Path) -> list[str] | None:
    grade.mkdir(exist_ok=True)
    return dict(ci_prepush.plan(root, "base", grade)).get(STEP)


@pytest.mark.feature("prepush-sdk-tests")
def test_a_test_file_that_loads_the_sdk_through_a_module_of_ours_is_refused_with_the_import_and_the_repair(
    checked: Path, only_sdk: Execute, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(checked, {PLANTED: AT_TOP}, "planted")
    assert ci_prepush.run(checked, "base", only_sdk) == 1
    said = capsys.readouterr().out
    assert f"::error::{PLANTED}: scripts.served loads the MCP SDK while tests are collected; {REPAIR}\n" in said
    assert f"ci_prepush: {STEP} failed; " in said
    assert not ci_prepush.passed(checked)


@pytest.mark.feature("prepush-sdk-tests")
def test_an_import_inside_a_test_outside_the_shared_worker_is_refused_by_test_name(
    checked: Path, only_sdk: Execute, capsys: pytest.CaptureFixture[str]
) -> None:
    other = f"{INSIDE.format(GROUP)}\n\ndef test_other():\n    from scripts.served import reads\n\n    assert reads\n"
    _commit(checked, {PLANTED: other}, "planted")
    assert ci_prepush.run(checked, "base", only_sdk) == 1
    said = capsys.readouterr().out
    mark = f"@pytest.mark.{collection_imports.SDK_GROUP}"
    assert f"::error::{PLANTED}: test_other loads the MCP SDK outside its shared worker; mark it with {mark}\n" in said


@pytest.mark.feature("prepush-sdk-tests")
def test_an_import_inside_a_marked_test_passes(
    checked: Path, only_sdk: Execute, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(checked, {PLANTED: INSIDE.format(GROUP)}, "planted")
    assert ci_prepush.run(checked, "base", only_sdk) == 0
    assert "MCP SDK in tests: 1 files, 0 problems\n" in capsys.readouterr().out
    assert ci_prepush.passed(checked)


@pytest.mark.feature("prepush-sdk-tests")
def test_every_offending_file_is_named_and_a_clean_one_beside_it_is_not(
    checked: Path, only_sdk: Execute, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {"tests/new/test_a.py": AT_TOP, "tests/new/test_b.py": "B = 1\n", "tests/new/test_c.py": AT_TOP}
    _commit(checked, files, "planted")
    assert ci_prepush.run(checked, "base", only_sdk) == 1
    said = capsys.readouterr().out
    assert "MCP SDK in tests: 3 files, 2 problems\n" in said
    assert "tests/new/test_a.py: scripts.served" in said and "tests/new/test_c.py: scripts.served" in said
    assert "test_b.py" not in said


@pytest.mark.feature("prepush-sdk-tests")
def test_a_changed_module_that_starts_to_load_the_sdk_is_refused_by_the_standing_test_that_imports_it(
    checked: Path, only_sdk: Execute, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(checked, {"tests/test_standing.py": "from scripts import plain\n\nassert plain\n"}, "standing")
    _git(checked, "branch", "-f", "base")
    _commit(checked, {"scripts/plain.py": "from scripts import kit\n\nVALUE = kit\n"}, "loads")
    assert ci_prepush.run(checked, "base", only_sdk) == 1
    said = capsys.readouterr().out
    assert "::error::tests/test_standing.py: scripts.plain loads the MCP SDK while tests are collected; " in said


@pytest.mark.feature("prepush-sdk-tests")
def test_only_the_tests_that_import_the_changed_module_or_below_it_straight_or_through_a_helper_are_read(
    checked: Path,
) -> None:
    files = {
        "scripts/pack/__init__.py": "import mcp\n",
        "scripts/pack/leaf.py": "LEAF = 1\n",
        "scripts/package.py": "P = 1\n",
        "tests/new/helpers.py": "from scripts.pack import mcp\n",
        "tests/new/test_helped.py": "from tests.new.helpers import mcp\n",
        "tests/new/test_below.py": "def test_below():\n    from scripts.pack.leaf import LEAF\n",
        "tests/new/test_beside.py": "from scripts.package import P\n",
        "tests/new/test_words.py": "NOTE = 'from scripts.pack import mcp'\n",
    }
    _commit(checked, files, "pack")

    assert sdk_tests.asked(checked, ["scripts/pack/__init__.py"]) == [
        "tests/new/test_below.py",
        "tests/new/test_helped.py",
    ]


@pytest.mark.feature("prepush-sdk-tests")
def test_a_changed_module_that_cannot_load_the_sdk_reads_no_test(
    checked: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation import scope

    def refuse(root: Path) -> dict[Path, str]:
        raise AssertionError("the tests folder was read")

    monkeypatch.setattr(scope, "read_tests", refuse)
    monkeypatch.chdir(checked)
    assert sdk_tests.main(["scripts/plain.py"]) == 0
    assert capsys.readouterr().out == "MCP SDK in tests: 0 files, 0 problems\n"


@pytest.mark.feature("prepush-sdk-tests")
def test_the_step_reads_the_python_files_the_push_adds_changes_or_renames(checked: Path, tmp_path: Path) -> None:
    _git(checked, "rm", "-q", "tests/test_beta.py")
    _git(checked, "mv", "tests/sub/test_gamma.py", "tests/sub/test_moved.py")
    _commit(checked, {PLANTED: AT_TOP, "scripts/plain.py": "VALUE = 2\n", "tests/data.json": "{}\n"}, "change")

    names = ["scripts/plain.py", PLANTED, "tests/sub/test_moved.py"]
    assert _command(checked, tmp_path / "grade") == [sys.executable, "-m", MODULE, *names]


@pytest.mark.feature("prepush-sdk-tests")
def test_a_push_without_a_python_file_gets_no_step_and_reads_no_hold(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse() -> None:
        raise AssertionError("the hold was read")

    monkeypatch.setattr(ci_prepush, "_redis", refuse)
    _commit(checked, {"tests/data.json": "{}\n", "docs/page.md": "words\n"}, "no Python file")

    assert _command(checked, tmp_path / "grade") is None


@pytest.mark.feature("prepush-sdk-tests")
def test_a_repository_without_the_check_gets_no_step(checked: Path, tmp_path: Path) -> None:
    _git(checked, "rm", "-q", CHECK)
    _commit(checked, {PLANTED: AT_TOP}, "planted")

    assert _command(checked, tmp_path / "grade") is None


@pytest.mark.feature("prepush-sdk-tests")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_step_is_left_out_once_its_hold_is_retired(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis, name = StoreDouble(), "_sdk_tests_step"
    metric = hold_expiry.HOLDS[name].metric
    redis.set(f"{hold_expiry.KEY}:{name}", f'{{"metric": "{metric}", "status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    _commit(checked, {PLANTED: AT_TOP}, "planted")

    assert (_command(checked, tmp_path / "grade") is not None) is planned


@pytest.mark.feature("prepush-sdk-tests")
def test_the_import_that_loads_the_sdk_is_named_and_a_clean_module_names_none(checked: Path) -> None:
    _commit(checked, {PLANTED: f"import os\n{AT_TOP}", "tests/new/test_os.py": "import os\n"}, "planted")

    assert collection_imports.heavy_import(checked, "tests.new.test_reads") == "scripts.served"
    assert collection_imports.heavy_import(checked, "scripts.kit") == "mcp"
    assert collection_imports.heavy_import(checked, "tests.new.test_os") == ""


@pytest.mark.feature("prepush-sdk-tests")
def test_a_package_of_the_test_that_loads_the_sdk_is_named(checked: Path) -> None:
    _commit(checked, {"tests/new/__init__.py": "import mcp\n", "tests/new/test_os.py": "import os\n"}, "planted")

    assert collection_imports.heavy_import(checked, "tests.new.test_os") == "tests.new"
