import importlib
from pathlib import Path
from types import ModuleType

import pytest

from scripts.swarm import fresh_proof
from scripts.swarm.lab_start_check import CannotTell

ROOT = Path(__file__).resolve().parents[2]


def checker() -> ModuleType:
    return importlib.import_module("scripts.feature_checks.coverage_loss")


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_registered_check_names_the_lost_line_with_the_installed_helper() -> None:
    check = checker().named
    assert fresh_proof.CHECKS["coverage-loss-named"] is check
    assert check()


@pytest.mark.feature("coverage-loss-proof-on-dev")
@pytest.mark.parametrize(
    ("kept", "broken"),
    [
        ("return text\n", 'return ""\n'),
        ("return text\n", 'return text.replace(":2 ran on base", ":1 ran on base")\n'),
        ("return 0\n", "return 1\n"),
    ],
    ids=["lost-line-omitted", "wrong-line-named", "helper-failed"],
)
def test_the_check_refuses_an_omitted_or_wrong_line_and_a_failed_helper(tmp_path: Path, kept: str, broken: str) -> None:
    package = tmp_path / "tests"
    package.mkdir()
    (package / "__init__.py").write_text(f"__path__.append({str(ROOT / 'tests')!r})\n")
    original = (ROOT / "tests/coverage_loss.py").read_text()
    assert original.count(kept) == 1
    (package / "coverage_loss.py").write_text(original.replace(kept, broken))
    assert not checker().named(tmp_path)


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_check_cannot_tell_without_the_installed_helper(tmp_path: Path) -> None:
    with pytest.raises(CannotTell):
        checker().named(tmp_path)
