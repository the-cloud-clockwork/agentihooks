"""The prepush step that refuses a touched test file importing the store double at module level."""

import sys
from pathlib import Path

import pytest

from scripts import ci_prepush
from scripts.ci_prepush import store_double
from tests.test_ci_prepush import _commit, _git, repo

__all__ = ["repo"]

STEP = "store double imports"
CHECK = "scripts/ci_prepush/store_double.py"
DOUBLE = "from tests." + "store_double import StoreDouble\n"
FAKE = "import " + "fakeredis\n"
INSIDE = f"def test_it() -> None:\n    {DOUBLE}"


@pytest.fixture
def checked(repo: Path) -> Path:
    _commit(repo, {CHECK: "", "tests/test_old.py": DOUBLE}, "check")
    _git(repo, "branch", "-f", "base")
    return repo


@pytest.mark.feature("prepush-store-double-import")
def test_a_touched_test_file_that_loads_the_double_at_import_is_refused_by_line(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(checked, {"tests/hive/test_new.py": f"import json\n{DOUBLE}", "tests/test_good.py": INSIDE}, "new")
    command = dict(ci_prepush.plan(checked, "base", tmp_path / "grade"))[STEP]
    assert command[:3] == [sys.executable, "-m", "scripts.ci_prepush.store_double"]
    assert sorted(command[3:]) == ["tests/hive/test_new.py", "tests/test_good.py"]
    monkeypatch.chdir(checked)

    assert store_double.main(command[3:]) == 1

    assert capsys.readouterr().out == (
        "store double imports: 1 errors in 2 touched test files\n"
        "::error::tests/hive/test_new.py:2 loads redis when the module is imported; "
        "import the double inside the function using it\n"
    )


@pytest.mark.feature("prepush-store-double-import")
@pytest.mark.parametrize(
    ("text", "lines"),
    [
        (DOUBLE, [1]),
        (FAKE, [1]),
        ("from tests import " + "store_double\n", [1]),
        (f"try:\n    {FAKE}except ImportError:\n    {FAKE}", [2, 4]),
        (f"class TestIt:\n    {DOUBLE}", [2]),
        (INSIDE, []),
        (f"class TestIt:\n    def test_it(self) -> None:\n        {DOUBLE}", []),
        (f"from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    {DOUBLE}", []),
        (f'JOB = """\n{DOUBLE}"""\n', []),
        ("from tests import store_doubles\n", []),
    ],
)
def test_only_an_import_that_runs_with_the_module_counts(text: str, lines: list[int]) -> None:
    assert store_double.loads(text) == lines


@pytest.mark.feature("prepush-store-double-import")
def test_the_step_reads_touched_test_modules_alone_and_needs_its_check(checked: Path, tmp_path: Path) -> None:
    _commit(checked, {"scripts/new.py": "N = 1\n", "tests/helper.py": DOUBLE}, "no test module")
    assert STEP not in dict(ci_prepush.plan(checked, "base", tmp_path / "none"))

    _commit(checked, {"tests/test_new.py": DOUBLE}, "new")
    assert STEP in dict(ci_prepush.plan(checked, "base", tmp_path / "touched"))

    _git(checked, "rm", "-q", CHECK)
    _git(checked, "commit", "-q", "-m", "no check")
    assert STEP not in dict(ci_prepush.plan(checked, "base", tmp_path / "absent"))


@pytest.mark.feature("prepush-store-double-import")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_store_double_step_is_left_out_once_its_hold_is_retired(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    redis.set(f"{hold_expiry.KEY}:{ci_prepush.DOUBLE_HOLD}", f'{{"status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    _commit(checked, {"tests/test_new.py": DOUBLE}, "new")

    assert (STEP in dict(ci_prepush.plan(checked, "base", tmp_path / "grade"))) is planned
