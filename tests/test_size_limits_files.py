from pathlib import Path

import pytest

from scripts import size_limits
from tests.test_size_limits import EIGHT_PARAMETERS, SEVEN_PARAMETERS, _recorded, _tree

pytestmark = pytest.mark.unit


def _graded(base: Path, head: Path, capsys: pytest.CaptureFixture[str], *names: str) -> tuple[int, str]:
    code = size_limits.main(["--base", str(base), "--head", str(head), "--files", *names])
    return code, capsys.readouterr().out


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_named_files_alone_are_graded(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _recorded(tmp_path / "base", {"mod.py": SEVEN_PARAMETERS, "far.py": SEVEN_PARAMETERS})
    head = _tree(
        tmp_path / "head",
        {"mod.py": EIGHT_PARAMETERS, "far.py": EIGHT_PARAMETERS, "tests/SIZE_ALLOWLIST.json": "{}\n"},
    )

    code, out = _graded(base, head, capsys, "mod.py", "notes.md")

    assert code == 1
    assert "mod.py::planted breaks PLR0913 at 8" in out
    assert "far.py" not in out


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_the_listed_units_outside_the_named_files_count_as_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {"mod.py": SEVEN_PARAMETERS, "far.py": EIGHT_PARAMETERS}
    base, head = _recorded(tmp_path / "base", files), _recorded(tmp_path / "head", files)

    assert _graded(base, head, capsys, "mod.py")[0] == 0
    assert _graded(base, head, capsys, "far.py")[0] == 0


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_a_named_file_that_is_gone_must_have_left_the_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    files = {"mod.py": SEVEN_PARAMETERS, "far.py": EIGHT_PARAMETERS}
    base, head = _recorded(tmp_path / "base", files), _recorded(tmp_path / "head", files)
    size_limits.subprocess.run(["git", "-C", str(head), "rm", "-qf", "far.py"], check=True)

    code, out = _graded(base, head, capsys, "far.py")

    assert code == 1
    assert "differs from the head's measurement" in out


@pytest.mark.feature("prepush-size-step-changed-files")
def test_a_listed_unit_in_a_named_file_with_colons_in_its_path_is_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _recorded(tmp_path / "head", {"odd::far.py": EIGHT_PARAMETERS})

    assert _graded(head, head, capsys, "odd::far.py")[0] == 0


@pytest.mark.feature("landing-checks-what-dev-moved")
@pytest.mark.parametrize("names", [[], ["notes.md"]])
def test_no_named_python_file_grades_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], names: list[str]
) -> None:
    head = _recorded(tmp_path / "head", {"far.py": EIGHT_PARAMETERS})

    assert _graded(head, head, capsys, *names)[0] == 0
