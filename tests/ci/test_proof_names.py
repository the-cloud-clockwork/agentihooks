from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_proof_names
from scripts.ci_select import defined_tests
from tests.carried_jobs import ROOT, carried

STEP = "Refuse a named test that does not exist"
SOURCE = """
import sys
from tests.shared import test_shared as test_imported

def test_plain(): ...
async def test_waits(): ...
def helper(): ...
test_built = helper
if sys.platform == "linux":
    def test_on_linux(): ...
try:
    import missing
except ImportError:
    def test_without_it(): ...
class TestGroup:
    def test_inside(self): ...
    def helper(self): ...
    class TestInner:
        def test_deep(self): ...
class TestChild(TestGroup):
    def test_own(self): ...
class Cases(Base):
    def test_case(self): ...
class Plain:
    def test_never_collected(self): ...
"""


def _steps(job: str) -> list[dict[str, Any]]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())
    return carried(workflow)["jobs"][job]["steps"]


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_a.py").write_text(SOURCE)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_ENV", str(tmp_path / "github-env"))
    monkeypatch.delenv("EXISTING_ONLY", raising=False)
    return tmp_path


@pytest.mark.feature("focused-proof-refuses-a-named-test-that-does-not-exist")
@pytest.mark.parametrize(
    "name",
    [
        "test_plain",
        "test_plain[a::b]",
        "test_waits",
        "test_imported",
        "test_built",
        "test_on_linux",
        "test_without_it",
        "TestGroup",
        "TestGroup::test_inside",
        "TestGroup::TestInner::test_deep",
        "TestChild::test_own",
        "TestChild::test_inside",
        "Cases::test_case",
    ],
)
def test_a_name_the_file_may_hold_is_accepted(checkout: Path, name: str) -> None:
    assert ci_proof_names.missing([f"tests/test_a.py::{name}"]) == []


@pytest.mark.feature("focused-proof-refuses-a-named-test-that-does-not-exist")
@pytest.mark.parametrize(
    "name",
    [
        "test_gone",
        "test_gone[a]",
        "test_plai",
        "helper",
        "test_inside",
        "test_plain::test_plain",
        "TestGone::test_inside",
        "TestGroup::test_gone",
        "TestGroup::helper",
        "TestGroup::TestInner::test_inside",
        "Plain::test_never_collected",
    ],
)
def test_a_name_the_file_does_not_hold_is_missing(checkout: Path, name: str) -> None:
    assert ci_proof_names.missing([f"tests/test_a.py::{name}"]) == [f"tests/test_a.py::{name}"]


@pytest.mark.feature("focused-proof-refuses-a-named-test-that-does-not-exist")
@pytest.mark.parametrize(
    "source",
    ["from tests.shared import *\n", "globals()['test_gone'] = print\n", "def broken(:\n"],
)
def test_a_file_whose_names_cannot_be_read_is_left_to_pytest(checkout: Path, source: str) -> None:
    (checkout / "tests/test_a.py").write_text(source)
    assert ci_proof_names.missing(["tests/test_a.py::test_gone"]) == []


@pytest.mark.feature("focused-proof-refuses-a-named-test-that-does-not-exist")
def test_only_named_tests_are_checked_and_a_directory_holds_none(checkout: Path) -> None:
    requested = ["tests/", "tests/test_a.py", "tests::test_plain"]
    assert ci_proof_names.missing(requested) == ["tests::test_plain"]


@pytest.mark.feature("focused-proof-refuses-a-named-test-that-does-not-exist")
def test_every_name_the_dev_round_splits_a_file_into_is_accepted() -> None:
    files = [path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").glob("test_ci_*.py")]
    split = {path: defined_tests((ROOT / path).read_text()) for path in files}
    named = [f"{path}::{name}" for path, names in split.items() if names for name in names[0]]
    assert len(named) > 100
    assert ci_proof_names.missing([str(ROOT / name) for name in named]) == []


@pytest.mark.feature("focused-proof-refuses-a-named-test-that-does-not-exist")
def test_the_check_is_red_and_names_every_missing_test(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(
        "TEST_PATHS", "tests/test_a.py::test_gone tests/test_a.py::test_plain tests/test_a.py::TestGroup::test_lost"
    )
    assert ci_proof_names.main() == 1
    assert capsys.readouterr().out.splitlines() == [
        "::error::Test tests/test_a.py::test_gone does not exist.",
        "::error::Test tests/test_a.py::TestGroup::test_lost does not exist.",
    ]
    assert not (checkout / "github-env").exists()


@pytest.mark.feature("focused-proof-refuses-a-named-test-that-does-not-exist")
def test_the_check_passes_silently_when_every_named_test_exists(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TEST_PATHS", "tests/test_a.py::test_plain tests/test_a.py")
    assert ci_proof_names.main() == 0
    assert capsys.readouterr().out == ""
    assert not (checkout / "github-env").exists()


@pytest.mark.feature("focused-proof-refuses-a-named-test-that-does-not-exist")
def test_existing_only_skips_a_missing_test_with_a_warning(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EXISTING_ONLY", "true")
    monkeypatch.setenv("TEST_PATHS", "tests/test_a.py::test_gone tests/test_a.py::test_plain")
    assert ci_proof_names.main() == 0
    assert capsys.readouterr().out == "::warning::Test tests/test_a.py::test_gone does not exist.\n"
    assert (checkout / "github-env").read_text() == "TEST_PATHS=tests/test_a.py::test_plain\n"


@pytest.mark.feature("focused-proof-refuses-a-named-test-that-does-not-exist")
def test_existing_only_is_red_when_no_requested_test_exists(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EXISTING_ONLY", "true")
    monkeypatch.setenv("TEST_PATHS", "tests/test_a.py::test_gone")
    assert ci_proof_names.main() == 1
    assert capsys.readouterr().out.splitlines()[-1] == "::error::No requested tests exist."
    assert not (checkout / "github-env").exists()


@pytest.mark.feature("focused-proof-refuses-a-named-test-that-does-not-exist")
@pytest.mark.parametrize(
    ("job", "work"),
    [
        ("tests-plan", "Split the requested tests into legs by recorded durations"),
        ("tests-one", "Fetch the history selected tests read"),
        ("tests-docker", "Fetch the history selected tests read"),
    ],
)
def test_the_proof_checks_the_names_before_its_work_starts(job: str, work: str) -> None:
    steps = _steps(job)
    names = [step.get("name", step.get("uses")) for step in steps]
    assert steps[names.index(STEP)] == {
        "name": STEP,
        "shell": "bash -e {0}",
        "run": "python -m scripts.ci_proof_names",
    }
    assert (
        names.index("Require explicit test paths")
        < names.index("actions/setup-python@v5")
        < names.index(STEP)
        < names.index(work)
    )
