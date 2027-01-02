import os
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.feature_checks import seat_brief_page_bytes
from scripts.gates import first_read
from tests.swarm.historical_check import rejects_predecessor

pytestmark = pytest.mark.unit
REPAIR = "2979141cbcefa1e3825e409a34858979ee00ed98"


@pytest.mark.feature("fresh-check-historical-source")
def test_a_check_that_sees_no_repair_is_rejected() -> None:
    with pytest.raises(AssertionError, match="pre-repair"):
        rejects_predecessor(lambda: True, first_read, REPAIR)


@pytest.mark.feature("fresh-check-historical-source")
def test_the_check_reads_the_parent_file_then_the_current_file() -> None:
    seen = []

    def check() -> bool:
        from scripts.gates import first_read as active

        seen.append(active.page_lines)
        return seat_brief_page_bytes.sized()

    rejects_predecessor(check, first_read, REPAIR)
    assert len(seen) == 2
    assert seen[0] is not first_read.page_lines
    assert seen[1] is first_read.page_lines


@pytest.mark.feature("fresh-check-historical-source")
def test_unavailable_history_fails_plainly_without_fetching() -> None:
    with pytest.raises(AssertionError, match="local history.*0000000.*first_read.py.*full_history"):
        rejects_predecessor(lambda: True, first_read, "0" * 40)


@pytest.mark.feature("fresh-check-historical-source")
def test_a_head_that_refuses_the_repair_is_rejected() -> None:
    with pytest.raises(AssertionError, match="current"):
        rejects_predecessor(lambda: False, first_read, REPAIR)


@pytest.mark.feature("fresh-check-historical-source")
@pytest.mark.parametrize("check", [lambda: True, lambda: (_ for _ in ()).throw(RuntimeError("check failed"))])
def test_the_current_module_is_restored_after_a_refusal_or_exception(check: Callable[[], bool]) -> None:
    from scripts import gates

    original = first_read.page_lines
    with pytest.raises((AssertionError, RuntimeError)):
        rejects_predecessor(check, first_read, REPAIR)
    assert sys.modules[first_read.__name__] is first_read
    assert getattr(gates, "first_read") is first_read
    assert first_read.page_lines is original


@pytest.mark.feature("fresh-check-historical-source")
def test_the_exact_parent_source_is_executed() -> None:
    import subprocess

    with patch("tests.swarm.historical_check.subprocess.run", wraps=subprocess.run) as show:
        rejects_predecessor(seat_brief_page_bytes.sized, first_read, REPAIR)
    show.assert_called_once_with(
        ["git", "show", f"{REPAIR}^:scripts/gates/first_read.py"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
        env=os.environ | {"GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
    )
