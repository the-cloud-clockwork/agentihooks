import shutil
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from scripts.feature_checks import power_cut_gate, power_cut_whole
from scripts.swarm import fresh_proof
from tests.chaos import gate, power, starters

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
USED = "      - uses: ./.github/actions/power-cut-whole\n        if: steps.key.outputs.hit != 'true'\n"
RUN = "      run: python -m tests.chaos.gate"


@pytest.mark.feature("power-cut-whole-wiring")
def test_the_job_of_the_power_cut_plays_it_whole_right_after_the_plays_of_the_keeper_alone() -> None:
    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["power-cut"]["steps"]
    used = [step.get("uses") for step in steps]
    whole = steps[used.index("./.github/actions/power-cut") + 1]
    assert whole == {"uses": "./.github/actions/power-cut-whole", "if": "steps.key.outputs.hit != 'true'"}
    assert used.count("./.github/actions/power-cut-whole") == 1


@pytest.mark.feature("power-cut-whole-wiring")
def test_the_action_plays_five_whole_cuts_in_a_row_through_the_gate_module_and_keeps_every_play() -> None:
    steps = yaml.safe_load((ROOT / ".github/actions/power-cut-whole/action.yml").read_text())["runs"]["steps"]
    [play] = [step for step in steps if "tests.chaos.gate" in str(step.get("run", ""))]
    assert play["run"] == power_cut_whole.PLAYED
    assert play["run"].endswith(" --whole") and " --plays 5 " in play["run"]
    assert play["env"] == {"PROOF_REPORT_DIR": "${{ runner.temp }}/power-cut-whole"}
    assert not {"if", "continue-on-error"} & set(play)
    assert (steps[-1]["if"], steps[-1]["with"]["path"]) == ("always()", "${{ runner.temp }}/power-cut-whole")
    assert (gate.WHOLE, gate.PLAYS, gate.AIM_S) == ("night-whole", 5, 600.0)
    scene = power.SCENES[gate.WHOLE]
    held = power.KEEPER_HELD_S
    assert scene == replace(power.NIGHT, name=scene.name, keeper=True, starters=True, keeper_after_s=held)
    assert held > float(starters.GRACE_S)


@pytest.mark.feature("power-cut-whole-wiring")
def test_the_fresh_session_check_of_the_whole_plays_holds_on_the_workflows_as_they_are() -> None:
    assert fresh_proof.CHECKS["power-cut-whole-held"] is power_cut_whole.held
    assert power_cut_whole.held()


WEAKENED = [
    ("workflows/test.yml", USED, ""),
    ("workflows/test.yml", USED, USED.replace("steps.key.outputs.hit != 'true'", "false")),
    ("workflows/test.yml", USED, USED + "        continue-on-error: true\n"),
    ("workflows/test.yml", " && needs.power-cut.result == 'success'", ""),
    ("actions/power-cut-whole/action.yml", "--plays 5", "--plays 1"),
    ("actions/power-cut-whole/action.yml", " --whole", ""),
    ("actions/power-cut-whole/action.yml", RUN, RUN.replace("run: ", "run: true || ")),
    ("actions/power-cut-whole/action.yml", RUN, "      continue-on-error: true\n" + RUN),
]


@pytest.mark.feature("power-cut-whole-wiring")
@pytest.mark.parametrize(("name", "kept", "weakened"), WEAKENED)
def test_the_fresh_session_check_fails_once_the_whole_plays_are_skipped_weakened_or_removed(
    tmp_path: Path, name: str, kept: str, weakened: str
) -> None:
    folder = tmp_path / ".github"
    shutil.copytree(power_cut_gate.GITHUB / "workflows", folder / "workflows")
    for action in ("power-cut", "power-cut-whole"):
        shutil.copytree(power_cut_gate.GITHUB / "actions" / action, folder / "actions" / action)
    assert power_cut_whole.held(folder)
    text = (folder / name).read_text()
    assert kept in text

    (folder / name).write_text(text.replace(kept, weakened))

    assert not power_cut_whole.held(folder)
