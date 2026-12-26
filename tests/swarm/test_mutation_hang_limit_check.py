"""The fresh session check that a mutant which hangs is ended by the limit of its test, not by that of its function."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import mutation_hang_limit
from scripts.swarm import fresh_proof
from tests.swarm.hold_discovery import tracked

ROOT = Path(__file__).resolve().parents[2]
WITHOUT_ENGINE = """
import sys

sys.modules.update(dict.fromkeys(("libcst", "mutmut", "pytest")))
from scripts.feature_checks import mutation_hang_limit

print(mutation_hang_limit.held())
"""

pytestmark = pytest.mark.unit


def _never_ends(self: object, pid: int, handle: int, page: object) -> None:
    return None


@pytest.mark.feature("mutation-spinning-test-ended")
@pytest.mark.parametrize(
    ("name", "value"),
    [("", None), ("SPIN_SECONDS", 1000.0), ("SPIN_SECONDS", 1.0), ("RETRY_SECONDS", 9999.0), ("RETRY_SECONDS", 1.0)],
)
def test_the_hang_check_fails_once_a_limit_moves(monkeypatch: pytest.MonkeyPatch, name: str, value: Any) -> None:
    load = mutation_hang_limit.limits

    def moved() -> Any:
        found = load()
        if name:
            setattr(found, name, value)
        return found

    monkeypatch.setattr(mutation_hang_limit, "limits", moved)
    assert mutation_hang_limit.held() is not bool(name)
    assert fresh_proof.CHECKS["mutation-hang-limit"]() is not bool(name)


@pytest.mark.feature("mutation-spinning-test-ended")
def test_the_hang_check_fails_once_the_watch_ends_no_mutant(monkeypatch: pytest.MonkeyPatch) -> None:
    load = mutation_hang_limit.limits

    def blind() -> Any:
        found = load()
        found.SpinWatch.end_when_spinning = _never_ends
        return found

    monkeypatch.setattr(mutation_hang_limit, "limits", blind)
    assert not mutation_hang_limit.held()


@pytest.mark.feature("mutation-spinning-test-ended")
def test_the_hang_check_runs_in_a_session_without_the_mutation_engine() -> None:
    source = tracked(ROOT / "scripts", ROOT).parent
    done = subprocess.run(
        [sys.executable, "-c", WITHOUT_ENGINE], cwd=source, capture_output=True, text=True, timeout=60, check=False
    )
    assert (done.stdout, done.returncode) == ("True\n", 0), done.stderr
