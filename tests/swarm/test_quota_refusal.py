from pathlib import Path

import pytest

from scripts.swarm.tick import SpawnError
from tests.swarm.test_capacity import _runtime_probe, account


@pytest.mark.feature("quota-refusal-every-account")
def test_a_refused_start_names_each_requested_account_and_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warned = account("warned", left=5)
    runtime, config, seen = _runtime_probe(
        tmp_path,
        monkeypatch,
        [warned, account("full", sessions=3), account("closed", cap=0), warned, account("cx", harness="codex")],
    )
    task = {"id": "p", "title": "Plan", "profile": "frontend"}
    with pytest.raises(SpawnError) as error:
        runtime.spawn(config, "plan", "planner@a1b2c3-0001", task)
    assert str(error.value) == (
        "no claude account has placeable quota seats: "
        "claude warned is at its week quota warning; "
        "claude full has all places taken (3/3); claude closed is closed"
    )
    assert error.value.status == "unavailable"
    assert seen == []
