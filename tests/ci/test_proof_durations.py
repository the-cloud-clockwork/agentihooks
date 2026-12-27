import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.feature_checks import proof_durations
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

PLAN, LEGS = (f"jobs/{job}/action.yml" for job in (proof_durations.PLAN, proof_durations.LEGS))
LOOKUP, RECORD = "Look up the newest durations a gate kept", "Record the one durations list every leg splits on"
RESTORE, ADOPT = "Restore exactly the recorded durations", "Adopt the durations of the gate"


@pytest.fixture
def github(tmp_path: Path) -> Path:
    folder = tmp_path / ".github"
    for name in ("workflows/test.yml", "workflows/proofs.yml", PLAN, LEGS):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(proof_durations.GITHUB / name, folder / name)
    return folder


def change(github: Path, name: str, step: str, fields: dict[str, Any] | None) -> None:
    document = yaml.safe_load((github / name).read_text())
    steps = document["runs"]["steps"]
    [found] = [item for item in steps if item.get("name") == step]
    if fields is None:
        steps.remove(found)
    else:
        found.update({key: {**found["with"], **value} if key == "with" else value for key, value in fields.items()})
    (github / name).write_text(yaml.safe_dump(document))


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_registered_check_holds_on_the_jobs_as_they_are(github: Path) -> None:
    assert fresh_proof.CHECKS["proof-durations-from-gate"] is proof_durations.from_gate
    assert proof_durations.from_gate()
    assert proof_durations.from_gate(github)


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_check_fails_on_the_form_before_the_fix(github: Path) -> None:
    for name, steps in ((PLAN, (LOOKUP, RECORD)), (LEGS, (RESTORE, ADOPT))):
        for step in steps:
            change(github, name, step, None)
    assert not proof_durations.from_gate(github)


@pytest.mark.feature("coverage-loss-proof-on-dev")
@pytest.mark.parametrize(
    ("name", "step", "fields"),
    [
        (PLAN, LOOKUP, None),
        (PLAN, LOOKUP, {"with": {"restore-keys": "durations-other-"}}),
        (PLAN, LOOKUP, {"with": {"key": "durations-other-1"}}),
        (PLAN, RECORD, None),
        (PLAN, RECORD, {"env": {"DURATIONS_KEY": "durations-merged-1"}}),
        (LEGS, RESTORE, None),
        (LEGS, RESTORE, {"with": {"key": "durations-merged-${{ github.sha }}"}}),
        (LEGS, RESTORE, {"with": {"restore-keys": "durations-merged-"}}),
        (LEGS, RESTORE, {"with": {"fail-on-cache-miss": False}}),
        (LEGS, RESTORE, {"continue-on-error": True}),
        (LEGS, RESTORE, {"if": "false"}),
        (LEGS, ADOPT, None),
        (LEGS, ADOPT, {"if": "false"}),
    ],
)
def test_the_check_fails_once_a_step_that_hands_the_list_over_is_gone_or_weakened(
    github: Path, name: str, step: str, fields: dict[str, Any] | None
) -> None:
    change(github, name, step, fields)
    assert not proof_durations.from_gate(github)


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_check_fails_once_the_full_check_keeps_its_durations_elsewhere(github: Path) -> None:
    workflow = github / "workflows/test.yml"
    text = workflow.read_text()
    assert "restore-keys: durations-merged-" in text
    workflow.write_text(text.replace("restore-keys: durations-merged-", "restore-keys: durations-next-"))
    assert not proof_durations.from_gate(github)
