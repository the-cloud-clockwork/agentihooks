"""The fresh session check of the mutation planner's narrow selection fails once the planner loses it."""

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.ci_mutation import plan
from scripts.feature_checks import mutation_traces_reaching
from scripts.swarm import fresh_proof
from tests.swarm.hold_discovery import tracked

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("mutation-plan-narrows-past-shared-inputs")
def test_the_live_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["mutation-traces-reaching-tests"] is mutation_traces_reaching.picked
    assert mutation_traces_reaching.picked()


@pytest.mark.feature("mutation-plan-narrows-past-shared-inputs")
def test_the_live_check_passes_in_a_session_without_the_test_packages() -> None:
    script = (
        "import importlib.util, sys\n"
        "importlib.util.find_spec = lambda name: None\n"
        "sys.modules.update(dict.fromkeys(('libcst', 'coverage')))\n"
        "from scripts.feature_checks import mutation_traces_reaching\n"
        "print(mutation_traces_reaching.picked(), 'pytest' in sys.modules)\n"
    )
    plain = tracked(ROOT / "scripts", ROOT).parent
    done = subprocess.run([sys.executable, "-c", script], cwd=plain, capture_output=True, text=True, timeout=60)
    assert done.stdout == "True False\n", done.stderr


@pytest.mark.feature("mutation-plan-narrows-past-shared-inputs")
@pytest.mark.parametrize(
    "name,answer",
    [("record_drift", lambda *_: None), ("narrow", lambda *_: ["tests/test_core.py::test_far"])],
    ids=["never-narrows", "picks-another-test"],
)
def test_the_live_check_fails_once_the_planner_picks_too_much_or_another_test(
    monkeypatch: pytest.MonkeyPatch, name: str, answer: Callable[..., object]
) -> None:
    monkeypatch.setattr(plan, name, answer)
    assert not mutation_traces_reaching.picked()
