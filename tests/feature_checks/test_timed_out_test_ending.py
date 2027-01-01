"""The session check the ending of a timed out test closes on: it holds on the code as it is and fails once the ending
is taken out."""

from pathlib import Path

import pytest

from scripts.feature_checks import timed_out_test_ending
from tests.feature_checks.test_landed_close_tick_page_tool_checks import holding

pytestmark = pytest.mark.unit

PLAYED = (
    "scripts/ci_leg_evidence.py",
    "scripts/ci_test_processes.py",
    "scripts/feature_checks/__init__.py",
    "scripts/feature_checks/timed_out_test_ending.py",
    "scripts/feature_checks/loaded_modules.py",
)


def copied(root: Path, old: str = "", new: str = "") -> Path:
    """A tree of the files the worker loads, with one piece of the plugin replaced."""
    for name in PLAYED:
        text = (timed_out_test_ending.ROOT / name).read_text()
        if old and name == "scripts/ci_leg_evidence.py":
            assert text.count(old) == 1
            text = text.replace(old, new)
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    (root / "scripts" / "__init__.py").touch()
    return root


@pytest.mark.feature("timed-out-test-ending-check")
def test_the_check_holds_here_and_on_a_copy_and_fails_once_the_ending_is_taken_out(tmp_path: Path) -> None:
    holding("timed-out-test-ends-processes", timed_out_test_ending.ended)
    assert timed_out_test_ending.ended(copied(tmp_path / "whole")) is True
    assert timed_out_test_ending.ended(copied(tmp_path / "without", "scope.end()", "pass")) is False
