import subprocess
import sys
from collections.abc import Iterator
from typing import Any

import pytest

from tests.gates.test_claim_stop_executor import (
    test_a_lifted_stop_never_blocks_the_claim_and_clear_restarts_the_streak as twin,
)

pytest_plugins = ["tests.gates.test_claim_stop_executor"]


@pytest.fixture
def busy() -> Iterator[None]:
    burners = [subprocess.Popen([sys.executable, "-S", "-c", "while True: pass"]) for _ in range(3)]
    yield
    for burner in burners:
        burner.kill()
        burner.wait()


@pytest.mark.timeout(60)
@pytest.mark.parametrize("scope", ["session", "agent", "task"])
@pytest.mark.parametrize("turn", range(10))
def test_thirty_runs_of_the_twin(busy: None, rig: Any, scope: str, turn: int) -> None:
    twin(rig, scope)


@pytest.mark.timeout(60)
@pytest.mark.parametrize("scope", ["session", "agent", "task"])
def test_the_twin_is_red_when_a_lift_is_ignored(rig: Any, scope: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.gates import test_claim_stop_executor as executor

    monkeypatch.setattr(executor, "lift_stops", lambda _rig, _scope: lambda: None)
    with pytest.raises(AssertionError):
        twin(rig, scope)
    assert rig.ledger_task()["state"] == "blocked"
