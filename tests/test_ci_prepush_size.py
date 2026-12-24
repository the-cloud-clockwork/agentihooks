import json
import subprocess
from pathlib import Path

import pytest

from scripts import ci_prepush
from tests.test_ci_prepush import _commit, _git
from tests.test_size_limits import EIGHT_PARAMETERS, SEVEN_PARAMETERS

pytestmark = pytest.mark.unit

GRADER = Path(ci_prepush.__file__).resolve().parents[1] / "size_limits.py"
NINE_PARAMETERS = "def planted(a, b, c, d, e, f, g, h, i):\n    return a\n"
EIGHT, NINE = {"PLR0913": 8}, {"PLR0913": 9}


def _listed(units: dict[str, dict[str, int]]) -> dict[str, str]:
    return {ci_prepush.ALLOWLIST: json.dumps(units) + "\n"}


@pytest.fixture
def sized(tmp_path: Path) -> Path:
    """A work branch off a base that holds the real grader, a file inside the limits and a listed one over them."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "base")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    files = {
        ci_prepush.GRADER: GRADER.read_text(),
        "mod.py": SEVEN_PARAMETERS,
        "far.py": EIGHT_PARAMETERS,
        **_listed({"far.py::planted": EIGHT}),
    }
    _commit(root, files, "base")
    _git(root, "checkout", "-q", "-b", "work")
    return root


def _graded(root: Path, grade: Path) -> tuple[int, str]:
    command = dict(ci_prepush.plan(root, "base", grade))["size limits"]
    result = subprocess.run(command, cwd=root, capture_output=True, text=True)
    return result.returncode, result.stdout


@pytest.mark.feature("prepush-size-step-changed-files")
def test_a_changed_file_over_a_limit_is_refused(sized: Path, tmp_path: Path) -> None:
    _commit(sized, {"mod.py": EIGHT_PARAMETERS}, "grow")

    code, out = _graded(sized, tmp_path / "grade")

    assert code == 1
    assert "mod.py::planted breaks PLR0913 at 8; it is not on the base allowlist" in out


@pytest.mark.feature("prepush-size-step-changed-files")
def test_an_added_file_over_the_line_limit_is_refused(sized: Path, tmp_path: Path) -> None:
    _commit(sized, {"long.py": "X = 1\n" * 3001}, "long")

    code, out = _graded(sized, tmp_path / "grade")

    assert code == 1
    assert "long.py breaks file-lines at 3001; it is not on the base allowlist" in out


@pytest.mark.feature("prepush-size-step-changed-files")
def test_a_listed_unit_that_grows_is_refused_with_its_entry_raised(sized: Path, tmp_path: Path) -> None:
    _commit(sized, {"far.py": NINE_PARAMETERS, **_listed({"far.py::planted": NINE})}, "grow")

    code, out = _graded(sized, tmp_path / "grade")

    assert code == 1
    assert "far.py::planted grew on PLR0913 from 8 to 9" in out


@pytest.mark.feature("prepush-size-step-changed-files")
def test_a_deleted_file_that_leaves_its_entry_behind_is_refused(sized: Path, tmp_path: Path) -> None:
    _git(sized, "rm", "-q", "far.py")
    _git(sized, "commit", "-qm", "drop")

    code, out = _graded(sized, tmp_path / "grade")

    assert code == 1
    assert "differs from the head's measurement" in out


@pytest.mark.feature("prepush-size-step-changed-files")
@pytest.mark.parametrize(
    "units",
    [
        {},
        {"far.py::planted": NINE},
        {"far.py::planted": EIGHT, "mod.py::planted": EIGHT},
        {"far.py::planted": EIGHT, "gone.py": {"file-lines": 3001}},
    ],
    ids=["dropped", "raised", "added", "added-for-no-file"],
)
def test_an_entry_edited_for_a_file_the_branch_leaves_alone_is_refused(
    sized: Path, tmp_path: Path, units: dict[str, dict[str, int]]
) -> None:
    _commit(sized, _listed(units), "edit the list")

    code, out = _graded(sized, tmp_path / "grade")

    assert code == 1
    assert "differs from the head's measurement" in out


@pytest.mark.feature("prepush-size-step-changed-files")
def test_an_unreadable_or_missing_allowlist_is_refused_by_the_grader(sized: Path, tmp_path: Path) -> None:
    _commit(sized, {ci_prepush.ALLOWLIST: "{\n"}, "break the list")
    code, out = _graded(sized, tmp_path / "broken")
    assert code == 1
    assert out.startswith("::error::")

    _git(sized, "rm", "-q", ci_prepush.ALLOWLIST)
    _git(sized, "commit", "-qm", "drop the list")
    code, out = _graded(sized, tmp_path / "missing")
    assert code == 1
    assert "differs from the head's measurement" in out


@pytest.mark.feature("prepush-size-step-changed-files")
def test_a_unit_moved_to_another_file_keeps_its_allowance(sized: Path, tmp_path: Path) -> None:
    _git(sized, "mv", "far.py", "near.py")
    _commit(sized, {"near.py": EIGHT_PARAMETERS, **_listed({"near.py::planted": EIGHT})}, "move")

    assert _graded(sized, tmp_path / "grade") == (0, "1 units over a limit, 1 on the base allowlist, 0 errors\n")


@pytest.mark.feature("prepush-size-step-changed-files")
def test_a_file_the_branch_leaves_alone_is_not_read(sized: Path, tmp_path: Path) -> None:
    _git(sized, "checkout", "-q", "base")
    _commit(sized, {"unread.py": "def broken(:\n"}, "a file no parser reads")
    _git(sized, "checkout", "-q", "-B", "work")
    _commit(sized, {"mod.py": "VALUE = 1\n"}, "change")

    assert _graded(sized, tmp_path / "grade") == (0, "0 units over a limit, 1 on the base allowlist, 0 errors\n")
