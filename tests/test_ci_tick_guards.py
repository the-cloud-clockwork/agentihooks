"""The tick equivalence workflow replays, budgets and grades the tick when it is dispatched."""

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]


def workflow(name: str) -> dict:
    """Load one workflow file."""
    return yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text())


def test_tick_equivalence_runs_characterisation_equivalence_and_load_budget() -> None:
    called = workflow("tick-equivalence")
    assert "workflow_call" in called[True]
    steps = called["jobs"]["tick-equivalence"]["steps"]
    runs = [step.get("run", "") for step in steps]
    assert "bash head/tests/swarm/tick_equivalence.sh" in runs
    [load] = [run for run in runs if "test_tick_load.py" in run]
    assert "refs/remotes/origin/dev" in load
    assert all(
        "if" not in step for step in steps if step.get("run") in (load, "bash head/tests/swarm/tick_equivalence.sh")
    )
    script = (ROOT / "tests/swarm/tick_equivalence.sh").read_text()
    assert "test_tick_matches_golden" in script
    assert "diff -ru tick-evidence/base tick-evidence/head" in script
    assert "|| true" not in script
    assert '[[ "$status" -le 1 ]]' in script


def test_tick_equivalence_holds_every_scenario_step_to_its_floor_unconditionally() -> None:
    steps = workflow("tick-equivalence")["jobs"]["tick-equivalence"]["steps"]
    [step] = [step for step in steps if "tick_scenarios/test_step_budgets.py" in step.get("run", "")]
    assert "if" not in step
    assert step["working-directory"] == "head"
    assert "|| true" not in step["run"]
    assert "continue-on-error" not in step
    [replay] = [item for item in steps if "bash head/tests/swarm/tick_equivalence.sh" in item.get("run", "")]
    assert steps.index(step) < steps.index(replay)
    assert 'cp "../base/$gate" "$gate"' in step["run"]
    assert "cd ../base" in step["run"]
    assert "from scripts.tick.steps.budgets import FLOORS" in step["run"]
    assert step["env"]["TICK_BUDGET_FLOORS"] == "${{ runner.temp }}/tick-step-floors.json"
    assert step["env"]["TICK_BUDGET_OUTPUT"] == "${{ github.workspace }}/tick-budget-evidence"
    [upload] = [item for item in steps if item.get("uses") == "./head/.github/actions/retry-upload"]
    assert set(upload["with"]["path"].split()) == {"tick-evidence", "tick-budget-evidence"}


def test_tick_equivalence_grades_the_pattern_and_catalogue_unconditionally() -> None:
    steps = workflow("tick-equivalence")["jobs"]["tick-equivalence"]["steps"]
    [pattern] = [
        step
        for step in steps
        if "scripts.tick_pattern" in step.get("run", "") and "scripts.tick.new_step" not in step.get("run", "")
    ]
    assert (
        'python -m scripts.tick_pattern --base "$GITHUB_WORKSPACE/base" --head "$GITHUB_WORKSPACE/head"'
        in pattern["run"]
    )
    assert "if [[ -f base/scripts/tick_pattern.py ]]; then" in pattern["run"]
    assert 'cd "$grader"' in pattern["run"]
    [catalogue] = [step for step in steps if step.get("run") == "python -m scripts.tick.catalogue check"]
    assert catalogue["working-directory"] == "head"
    assert all("if" not in step and "continue-on-error" not in step for step in (pattern, catalogue))


def test_tick_equivalence_round_trips_a_scaffolded_step_and_skips_only_before_the_scaffold() -> None:
    steps = workflow("tick-equivalence")["jobs"]["tick-equivalence"]["steps"]
    [step] = [step for step in steps if "python -m scripts.tick.new_step" in step.get("run", "")]
    run = step["run"]
    assert "if" not in step and "continue-on-error" not in step and "|| true" not in run
    assert step["env"]["PYTHONPATH"] == "${{ runner.temp }}/scaffold-round-trip"
    skip = (
        "if [[ ! -f head/scripts/tick/new_step.py ]]; then\n"
        "  if [[ -f base/scripts/tick/new_step.py ]]; then\n"
        '    echo "::error::The head removes the step scaffold the base holds"\n'
        "    exit 1\n"
        "  fi\n"
        '  echo "::notice::'
    )
    assert run.startswith(skip)
    assert run.count("exit 0") == 1
    assert 'cp -a head "$copy"' in run
    assert "xargs -r -d '\\n' git add -- < written.txt" in run
    order = [
        'assert scripts.__file__.startswith(sys.argv[1] + "/")',
        'python -m scripts.tick.new_step "round trip probe"',
        'python -m scripts.tick.new_step --check "round trip probe"',
        "python -m scripts.tick.catalogue check",
        'if [[ -f "$GITHUB_WORKSPACE/base/scripts/tick_pattern.py" ]]; then',
        'cd "$grader"',
        'python -m scripts.tick_pattern --base "$GITHUB_WORKSPACE/head" --head "$copy"',
    ]
    assert [run.index(each) for each in order] == sorted(run.index(each) for each in order)
    assert steps.index(step) < next(i for i, each in enumerate(steps) if "tick_equivalence.sh" in each.get("run", ""))
