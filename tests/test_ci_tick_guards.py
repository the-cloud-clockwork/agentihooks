"""Tick guards run on every pull request that touches the tick and feed the required gate."""

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_ci_hosted_lanes import _evaluate

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]


def workflow(name: str) -> dict:
    """Load one workflow file."""
    return yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text())


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("scripts/tick/engine.py", "true"),
        ("scripts/tick/registry.py", "true"),
        ("scripts/tick/steps/tick_reaper.py", "true"),
        ("scripts/tick/adapters/ledger.py", "true"),
        ("scripts/swarm/tick.py", "true"),
        ("scripts/swarm/tick_reaper.py", "true"),
        ("scripts/swarm/scheduled_tick.py", "true"),
        ("tests/swarm/tick_scenarios/goldens.json", "true"),
        ("tests/swarm/tick_equivalence.sh", "true"),
        ("tests/swarm/test_tick_load.py", "true"),
        (".github/workflows/tick-equivalence.yml", "true"),
        ("README.md", "false"),
        ("scripts/swarm/store.py", "true"),
        ("scripts/swarm/lease.py", "true"),
        ("scripts/swarm/ledger_client.py", "true"),
        ("scripts/swarm/health/checks.py", "true"),
        ("tests/swarm/test_tick.py", "true"),
        ("tests/swarm/test_tick_idle.py", "true"),
        ("tests/swarm/test_tick_claims.py", "true"),
        ("tests/swarm/test_delivery.py", "true"),
        ("scripts/swarm/cli.py", "false"),
        ("tests/swarm/test_store.py", "false"),
        ("scripts/tick_pattern.py", "true"),
        ("scripts/size_limits.py", "true"),
        ("tests/TICK_PATTERN_ALLOWLIST.json", "true"),
        ("tests/tick/test_catalogue.py", "true"),
        ("tests/tick/steps/test_common.py", "true"),
        ("tests/swarm/tick_scenarios/steps.json", "true"),
        ("profiles/package/skills/tick-step/SKILL.md", "true"),
        ("profiles/package/rules/tick-pattern.md", "true"),
        ("docs/reference/tick-step-catalogue.md", "true"),
        ("profiles/package/rules/delivery-tiers.md", "false"),
        ("tests/test_tick_pattern_other.py", "false"),
    ],
)
def test_tick_guard_selection(path: str, expected: str, tmp_path: Path) -> None:
    steps = workflow("writer-lock")["jobs"]["inputs"]["steps"]
    step = next(step for step in steps if step.get("id") == "tick")
    paths = tmp_path / "tick-paths"
    paths.write_bytes(path.encode() + b"\0")
    output = tmp_path / "output"
    git = tmp_path / "git"
    git.write_text(
        '#!/usr/bin/env bash\nif [[ "$*" == *merge-base* ]]; then echo base; else cat "$RUNNER_TEMP/tick-paths"; fi\n'
    )
    git.chmod(0o755)
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", step["run"]],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(output),
            "PR_BASE": "base",
            "PR_HEAD": "head",
            "TICK_INPUTS": step["env"]["TICK_INPUTS"],
        },
        check=True,
    )
    assert output.read_text() == f"due={expected}\n"


def test_tick_guards_feed_the_required_gate_on_selected_pull_requests() -> None:
    tests = workflow("test")["jobs"]
    assert "writer-lock" in tests["gate-required"]["needs"]
    assert "github.event_name == 'pull_request'" in tests["writer-lock"]["if"]
    lock = workflow("writer-lock")["jobs"]
    caller = lock["tick"]
    assert caller["needs"] == ["inputs"]
    assert caller["if"] == "github.event_name == 'pull_request' && needs.inputs.outputs.tick == 'true'"
    assert caller["uses"] == "./.github/workflows/tick-equivalence.yml"
    assert lock["inputs"]["outputs"]["tick"] == "${{ steps.tick.outputs.due }}"


@pytest.mark.parametrize(
    ("github", "inputs", "head", "base"),
    [
        ({"event_name": "schedule", "sha": "main-sha"}, {}, "refs/heads/dev", "main-sha"),
        ({"event_name": "workflow_dispatch", "sha": "branch-sha"}, {"base": "dev"}, "branch-sha", "dev"),
        (
            {
                "event_name": "pull_request",
                "sha": "merge-sha",
                "event": {"pull_request": {"head": {"sha": "head-sha"}, "base": {"sha": "base-sha"}}},
            },
            {},
            "head-sha",
            "base-sha",
        ),
    ],
    ids=["schedule", "dispatch", "pull-request"],
)
def test_tick_equivalence_grades_the_newest_dev_head_against_main_on_a_schedule(
    github: dict[str, Any], inputs: dict[str, str], head: str, base: str
) -> None:
    steps = workflow("tick-equivalence")["jobs"]["tick-equivalence"]["steps"]
    refs = {step["with"]["path"]: step["with"]["ref"] for step in steps if step.get("uses") == "actions/checkout@v4"}
    assert _evaluate(refs["head"], inputs, **github) == head
    assert _evaluate(refs["base"], inputs, **github) == base


def test_tick_equivalence_is_scheduled_once_a_day() -> None:
    [entry] = workflow("tick-equivalence")[True]["schedule"]
    minute, hour, *days = entry["cron"].split()
    assert minute.isdecimal() and hour.isdecimal()
    assert days == ["*", "*", "*"]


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


SCENARIO = """import os
from pathlib import Path

import product
import pytest


@pytest.mark.parametrize("name", ["one-tick"])
def test_tick_matches_golden(name: str) -> None:
    from tests.double import observe

    output = Path(os.environ["TICK_CHARACTERISATION_OUTPUT"])
    output.mkdir(parents=True, exist_ok=True)
    (output / f"{name}.json").write_text(observe(product.ACTION) + "\\n")


def test_dropped_reap_action_breaks_golden() -> None:
    pass
"""
DOUBLE = """from importlib import import_module


def observe(action: str) -> str:
    return import_module("tests.double_client").observe(action)
"""
CLIENT = """from tests import guard


def observe(action: str) -> str:
    return guard.allow(action)
"""
GUARD = """def allow(action: str) -> str:
    return action
"""


def replay_two_trees(workspace: Path, head_action: str) -> subprocess.CompletedProcess[str]:
    """Replay a head scenario whose helper the base lacks, and whose helper needs a newer copy of one the base has."""
    trees = {
        "base": {"product.py": "ACTION = 'reap'\n", "tests/guard.py": ""},
        "head": {
            "product.py": f"ACTION = {head_action!r}\n",
            "tests/guard.py": GUARD,
            "tests/double.py": DOUBLE,
            "tests/double_client.py": CLIENT,
            "tests/swarm/tick_scenarios/test_characterisation.py": SCENARIO,
        },
    }
    for side, files in trees.items():
        shared = {
            "tests/__init__.py": "",
            "tests/swarm/__init__.py": "",
            "tests/swarm/tick_scenarios/goldens.json": '{"tick/one": {}}',
        }
        for name, text in (shared | files).items():
            path = workspace / side / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    env = {name: value for name, value in os.environ.items() if not name.startswith(("PYTEST_", "PYTHON", "TICK_"))}
    return subprocess.run(
        ["bash", str(ROOT / "tests/swarm/tick_equivalence.sh")],
        cwd=workspace,
        env=env | {"PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"},
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )


@pytest.mark.feature("tick-equivalence-replays-head-helpers")
def test_a_scenario_whose_helper_the_base_lacks_is_replayed(tmp_path: Path) -> None:
    replay = replay_two_trees(tmp_path, "reap")
    assert replay.returncode == 0, replay.stdout
    assert (tmp_path / "tick-evidence/base/one-tick.json").read_text() == "reap\n"


@pytest.mark.feature("tick-equivalence-replays-head-helpers")
def test_a_planted_difference_turns_the_replay_red_when_the_base_lacks_the_helper(tmp_path: Path) -> None:
    replay = replay_two_trees(tmp_path, "keep")
    assert replay.returncode == 1, replay.stdout
    assert "-reap\n+keep\n" in replay.stdout


@pytest.mark.feature("tick-equivalence-replays-head-helpers")
def test_the_pages_name_the_daily_run_on_the_batch_pool() -> None:
    timing = (ROOT / "docs/ci-timing.md").read_text()
    [row] = [line for line in timing.splitlines() if line.startswith("| `tick-equivalence.yml` |")]
    page = (ROOT / "docs/reference/tick-pattern-gate.md").read_text()
    section = page.partition("#### When it runs\n")[2].partition("\n### ")[0]
    assert "daily" in row and "batch pool" in row
    [entry] = workflow("tick-equivalence")[True]["schedule"]
    minute, hour, *_ = entry["cron"].split()
    assert f"Once a day at {int(hour):02}:{int(minute):02} UTC" in section and "batch pool" in section
    assert "Only by hand" not in section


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
