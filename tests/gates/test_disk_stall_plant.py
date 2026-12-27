import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.gates.test_claim_stop_scheduler_startup import (
    supervisor_starts_during_readiness_probe,  # noqa: F401
)
from tests.gates.test_claim_stop_scheduler_startup import (
    test_lifted_stop_passes_when_supervisor_starts_during_the_readiness_probe as late_start,
)

pytest_plugins = ["tests.gates.test_claim_stop_executor"]


@pytest.fixture(autouse=True)
def commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Path:
    log = tmp_path / "commits.jsonl"
    monkeypatch.setenv("PLANT_LOG", str(log))
    monkeypatch.setenv("PLANT_STALL_S", "50" if "stalled" in request.node.name else "0")
    return log


@pytest.mark.timeout(170)
def test_which_stops_commit_to_the_ledger(commits: Path, rig: Any) -> None:
    def written() -> list[dict[str, Any]]:
        return [json.loads(line) for line in commits.read_text().splitlines()] if commits.exists() else []

    print("SETUP COMMITS", written())
    counts = []
    for _ in range(3):
        before = len(written())
        code = rig.stop().returncode
        counts.append((code, len(written()) - before))
    print("STOP COMMITS", counts, written()[-1:])
    assert [code for code, _ in counts] == [2, 2, 0]
    assert [found > 0 for _, found in counts] == [False, False, True]


@pytest.mark.timeout(60)
@pytest.mark.parametrize("scope", ["session", "agent", "task"])
def test_late_start_passes_with_the_disk_stalled(commits: Path, rig: Any, scope: str) -> None:
    late_start(rig, scope)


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
def test_thirty_runs_on_a_busy_runner(busy: None, rig: Any, scope: str, turn: int) -> None:
    late_start(rig, scope)
