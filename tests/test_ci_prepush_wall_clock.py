"""The check before a push refuses a changed test that asserts elapsed seconds without the wall clock mark."""

import subprocess
import sys
from collections.abc import Callable
from importlib import import_module
from pathlib import Path

import pytest

from scripts import ci_prepush
from tests.test_ci_prepush import _commit, _git, repo

__all__ = ["repo"]

STEP = "wall clock markers"
MODULE = "scripts.ci_wall_clock"
CHECK = "scripts/ci_wall_clock.py"
PLANTED = "tests/new/test_speed.py"
UNMARKED = "import time\n\n\ndef test_speed():\n    start = time.monotonic()\n    assert time.monotonic() - start < 1\n"
MARKED = "import pytest\n" + UNMARKED.replace("def test_speed", "@pytest.mark.wall_clock\ndef test_speed")
Execute = Callable[[list[str], Path, dict[str, str]], subprocess.CompletedProcess[str]]


@pytest.fixture
def checked(repo: Path) -> Path:
    """A base that holds the marker check and one unmarked test of an earlier landing."""
    _commit(repo, {CHECK: "", "tests/test_standing.py": UNMARKED}, "checked")
    _git(repo, "branch", "-f", "base")
    return repo


@pytest.fixture
def only_markers(monkeypatch: pytest.MonkeyPatch) -> Execute:
    """Run the marker step in this process, from the repository root, and take every other step as green."""

    def execute(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if command[2] != MODULE:
            return subprocess.CompletedProcess(command, 0)
        monkeypatch.chdir(cwd)
        return subprocess.CompletedProcess(command, import_module(command[2]).main(command[3:]))

    return execute


def _command(root: Path, grade: Path) -> list[str] | None:
    grade.mkdir(exist_ok=True)
    return dict(ci_prepush.plan(root, "base", grade)).get(STEP)


@pytest.mark.feature("prepush-wall-clock-markers")
def test_an_unmarked_elapsed_test_in_a_change_is_refused_by_name_and_passes_once_marked(
    checked: Path, only_markers: Execute, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(checked, {PLANTED: UNMARKED}, "planted")
    assert ci_prepush.run(checked, "base", only_markers) == 1
    said = capsys.readouterr().out
    assert f"::error::{PLANTED}:6: test_speed requires pytest.mark.wall_clock\n" in said
    assert f"ci_prepush: {STEP} failed; " in said
    assert not ci_prepush.passed(checked)

    _commit(checked, {PLANTED: MARKED}, "marked")
    assert ci_prepush.run(checked, "base", only_markers) == 0
    assert "Wall clock markers: 1 files, 1 elapsed bounds, 0 problems\n" in capsys.readouterr().out
    assert ci_prepush.passed(checked)


@pytest.mark.feature("prepush-wall-clock-markers")
def test_only_the_test_files_the_push_adds_changes_or_renames_are_read(checked: Path, tmp_path: Path) -> None:
    _git(checked, "rm", "-q", "tests/test_beta.py")
    _git(checked, "mv", "tests/sub/test_gamma.py", "tests/sub/test_moved.py")
    files = {PLANTED: MARKED, "tests/test_alpha.py": "A = 2\n", "tests/caf\u00e9.py": "C = 1\n"}
    _commit(checked, {**files, "tests/data.json": "{}\n", "scripts/alpha.py": "A = 2\n"}, "change")

    assert _command(checked, tmp_path / "grade") == [
        sys.executable,
        "-m",
        MODULE,
        "--files",
        "tests/caf\u00e9.py",
        PLANTED,
        "tests/sub/test_moved.py",
        "tests/test_alpha.py",
    ]


@pytest.mark.feature("prepush-wall-clock-markers")
def test_a_push_without_a_changed_test_file_gets_no_step_and_reads_no_hold(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse() -> None:
        raise AssertionError("the hold was read")

    monkeypatch.setattr(ci_prepush, "_redis", refuse)
    _git(checked, "rm", "-q", "tests/test_beta.py")
    _commit(checked, {"scripts/alpha.py": "A = 2\n", "tests/data.json": "{}\n"}, "no test file left")

    assert _command(checked, tmp_path / "grade") is None


@pytest.mark.feature("prepush-wall-clock-markers")
def test_a_repository_without_the_marker_check_gets_no_step(checked: Path, tmp_path: Path) -> None:
    _git(checked, "rm", "-q", CHECK)
    _commit(checked, {PLANTED: UNMARKED}, "planted")

    assert _command(checked, tmp_path / "grade") is None


@pytest.mark.feature("prepush-wall-clock-markers")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_step_is_left_out_once_its_hold_is_retired(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis, name = StoreDouble(), "_wall_clock_step"
    metric = hold_expiry.HOLDS[name].metric
    redis.set(f"{hold_expiry.KEY}:{name}", f'{{"metric": "{metric}", "status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    _commit(checked, {PLANTED: MARKED}, "marked")

    assert (_command(checked, tmp_path / "grade") is not None) is planned


@pytest.mark.feature("prepush-processor-time-bounds")
def test_a_fixed_processor_allowance_is_refused_and_growth_is_accepted_by_the_push(
    checked: Path, only_markers: Execute, capsys: pytest.CaptureFixture[str]
) -> None:
    source = (
        "import time\n"
        "def measure(size):\n"
        "    start = time.process_time()\n"
        "    work(size)\n"
        "    return time.process_time() - start\n"
        "def test_processor():\n"
        "    small, large = measure(10), measure(20)\n"
        "    assert large < 1\n"
    )
    _commit(checked, {PLANTED: source}, "fixed processor time")
    assert ci_prepush.run(checked, "base", only_markers) == 1
    output = capsys.readouterr().out
    assert PLANTED in output and "test_processor" in output
    assert "measure growth between two sizes instead" in output
    assert not ci_prepush.passed(checked)

    _commit(checked, {PLANTED: source.replace("large < 1", "large < small * 3")}, "growth")
    assert ci_prepush.run(checked, "base", only_markers) == 0
    assert ci_prepush.passed(checked)
