"""Lint and Semgrep gate steps grade the head with the protected grader's modules and config, the head only as data."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_marker_vectors
from tests.test_ci_hosted_lanes import _evaluate
from tests.test_ci_semgrep import PARALLEL, _mode, _run_text

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
VECTORS = "tests/fixtures/marker-idempotency-vectors.json"
LINT_SELECT = 'select = ["E", "F", "I", "W"]'
QUOTE_STYLE = 'quote-style = "double"'
GRADER_CHECKOUT = "Check out the protected grader"
BASE_CHECKOUT = "Check out the base revision"
FLOORS = "Guard rules hold on their fixtures and at their computed floors"
SCENARIOS = {"dev-unmoved": (False, False), "dev-moved": (True, False), "head-merged-dev": (True, True)}
EVENT_BASE_GRADERS = {
    ("test.yml", "lab-authority", "grader"),
    ("test.yml", "lab-verdict", "grader"),
    ("test.yml", "gate-required", "grader"),
    ("test.yml", "select", "provenance-grader"),
    ("test.yml", "select", GRADER_CHECKOUT),
    ("test.yml", "sonar-prepare", "Carry the pull request runs' coverage of the reused tests"),
    ("test.yml", "type-gate", GRADER_CHECKOUT),
    ("test.yml", "mutation-plan", GRADER_CHECKOUT),
    ("test.yml", "mutation-stats", "Check out the protected mutation grader"),
    ("test.yml", "mutation-shard", "Check out the protected mutation grader"),
    ("proofs.yml", "mutation-plan", GRADER_CHECKOUT),
    ("proofs.yml", "gate-mutation-stats", "Check out the protected mutation grader"),
    ("proofs.yml", "mutation-shard", "Check out the protected mutation grader"),
}
FOR_LOOP = "Refuse a command substitution as a for loop word list"
CHART_STEPS = {
    "chart_pod_templates.py": "A chart version bump leaves every pod template unchanged",
    "chart_timers.py": "Charts render no CronJob outside the scheduler",
}
UNWIRED = "on: pull_request\njobs:\n  planted:\n    runs-on: ubuntu-latest\n    steps:\n      - run: 'true'\n"
STALE = 'import argparse\n\nparser = argparse.ArgumentParser()\nparser.add_argument("vectors", nargs="?")\nparser.parse_args()\n'
PLANTED = 'print("planted head copy ran")\nraise SystemExit(0)\n'
BASE_GRADED = "0 rendered CronJob objects and 0 failed renders across 11 renders of 1 charts."
IGNORES_ROOT = f'print("{BASE_GRADED}")\nraise SystemExit(0)\n'
REFUSED = "The protected grader's copy of tests/ci_charts/{} does not grade the tree --root names"


def _steps(workflow: str, job: str) -> dict[str, dict[str, Any]]:
    jobs = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())["jobs"]
    return {step.get("name", ""): step for step in jobs[job]["steps"]}


def _lint(name: str) -> str:
    return _steps("test.yml", "lint")[name]["run"]


def _lint_actions(name: str) -> str:
    return _steps("test.yml", "lint-actions")[name]["run"]


def _run(
    command: str, head: Path, runner: Path, grader: Path = ROOT, *, no_site: bool = False
) -> subprocess.CompletedProcess[str]:
    tools = runner / "bin"
    if not tools.exists():
        tools.mkdir(parents=True)
        (runner / "grader").symlink_to(grader)
        flags = "-S " if no_site else ""
        (tools / "python").write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" {flags}"$@"\n')
        (tools / "python").chmod(0o755)
    env = {
        **os.environ,
        "RUNNER_TEMP": str(runner),
        "GITHUB_WORKSPACE": str(head),
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
    }
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", command],
        cwd=head,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


def _python_head(tmp_path: Path) -> Path:
    head = tmp_path / "head"
    for folder in ("hooks", "scripts", "tests"):
        (head / folder).mkdir(parents=True)
    return head


def _planted_module(head: Path, module: str) -> None:
    (head / "scripts/__init__.py").write_text("")
    (head / f"scripts/{module}.py").write_text("raise SystemExit(0)\n")


def _stale_grader(tmp_path: Path, script: str, source: str = STALE) -> Path:
    grader = tmp_path / "stale-grader"
    (grader / script).parent.mkdir(parents=True)
    (grader / script).parent.joinpath("__init__.py").write_text("")
    (grader / script).write_text(source)
    return grader


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name)
    _git(repo, "add", name)
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


def _pull_request(tmp_path: Path, *, moved: bool, merged: bool) -> tuple[Path, dict[str, str]]:
    """Return a checkout of a pull request merge ref with an origin remote, and its event base, the dev head the merge
    ref was built on and the dev tip the job fetches; dev moves before the push and again after it when moved, and the
    head merges the moved dev before the push when merged."""
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    _git(tmp_path, "init", "-q", "--bare", "-b", "dev", str(origin))
    _git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    _git(tmp_path, "init", "-q", "-b", "dev", str(repo))
    _git(repo, "remote", "add", "origin", str(origin))
    event = _commit(repo, "event")
    _git(repo, "checkout", "-q", "-b", "head")
    _commit(repo, "own")
    _git(repo, "checkout", "-q", "dev")
    parent = _commit(repo, "landed") if moved else event
    if merged:
        _git(repo, "checkout", "-q", "head")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-edit", "dev")
        _git(repo, "checkout", "-q", "dev")
    tip = _commit(repo, "later") if moved else event
    _git(repo, "push", "-q", "origin", "dev")
    _git(repo, "fetch", "-q", "origin")
    _git(repo, "checkout", "-q", "--detach", parent)
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-ff", "--no-edit", "head")
    return repo, {"event": event, "parent": parent, "tip": tip}


def _context(event: str) -> dict[str, Any]:
    return {"event_name": "pull_request", "base_ref": "dev", "event": {"pull_request": {"base": {"sha": event}}}}


def _semgrep_inputs(event: str) -> dict[str, Any]:
    caller = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["semgrep"]
    return {"inputs": {"base": _evaluate(caller["with"]["base"], **_context(event))}}


def _run_step(step: dict[str, Any], repo: Path, runner: Path, context: dict[str, Any]) -> None:
    env = {name: str(_evaluate(value, **context)) for name, value in step.get("env", {}).items()}
    tools = f"{runner / 'bin'}{os.pathsep}{os.environ['PATH']}"
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        cwd=repo,
        env={**os.environ, **env, "RUNNER_TEMP": str(runner), "PATH": tools},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def _event_base_graders(workflows: dict[str, Any]) -> set[tuple[str, str, str]]:
    """Return the workflow, job and step name, or checkout path, of every protected grader copy, a worktree at
    `$RUNNER_TEMP/grader` or a checkout whose path names a grader, that reads the pull request event base."""
    found = set()
    for name, workflow in workflows.items():
        for job, body in workflow.get("jobs", {}).items():
            for step in body.get("steps") or []:
                run, given = step.get("run", ""), step.get("with", {})
                path = str(given.get("path", ""))
                grader = 'worktree add --detach "$RUNNER_TEMP/grader"' in run or path.endswith("grader")
                if grader and "github.event.pull_request.base.sha" in f"{step.get('env', {})} {given} {run}":
                    found.add((name, job, step.get("name") or path))
    return found


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_a_head_config_that_drops_a_rule_stays_red_under_the_grader_config(tmp_path: Path) -> None:
    head = _python_head(tmp_path)
    config = (ROOT / "pyproject.toml").read_text()
    assert LINT_SELECT in config
    (head / "pyproject.toml").write_text(config.replace(LINT_SELECT, 'select = ["E", "I", "W"]'))
    (head / "hooks/planted.py").write_text("import os\n")
    own = _run("python -P -m ruff check hooks/ scripts/ tests/", head, tmp_path / "runner")
    graded = _run(_lint("Lint check"), head, tmp_path / "runner")
    assert own.returncode == 0, own.stdout + own.stderr
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert "F401" in graded.stdout


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_a_head_shadow_ruff_package_cannot_pass_the_lint_check(tmp_path: Path) -> None:
    head = _python_head(tmp_path)
    (head / "ruff").mkdir()
    (head / "ruff/__init__.py").write_text("")
    (head / "ruff/__main__.py").write_text("raise SystemExit(0)\n")
    (head / "hooks/planted.py").write_text("import os\n")
    graded = _run(_lint("Lint check"), head, tmp_path / "runner")
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert "F401" in graded.stdout


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_the_lint_check_also_holds_a_rule_the_head_adds(tmp_path: Path) -> None:
    head = _python_head(tmp_path)
    config = (ROOT / "pyproject.toml").read_text()
    (head / "pyproject.toml").write_text(config.replace(LINT_SELECT, 'select = ["E", "F", "I", "W", "UP"]'))
    (head / "hooks/planted.py").write_text("from typing import List\n\nNAMES: List[str] = []\n")
    graded = _run(_lint("Lint check"), head, tmp_path / "runner")
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert "UP006" in graded.stdout


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_a_head_formatter_config_stays_red_under_the_grader_config(tmp_path: Path) -> None:
    head = _python_head(tmp_path)
    config = (ROOT / "pyproject.toml").read_text()
    assert QUOTE_STYLE in config
    (head / "pyproject.toml").write_text(config.replace(QUOTE_STYLE, 'quote-style = "single"'))
    (head / "hooks/planted.py").write_text("NAME = 'planted'\n")
    own = _run("python -P -m ruff format --check hooks/ scripts/ tests/", head, tmp_path / "runner")
    graded = _run(_lint("Format check"), head, tmp_path / "runner")
    assert own.returncode == 0, own.stdout + own.stderr
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert "hooks/planted.py" in graded.stdout


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_a_head_wiring_check_that_passes_itself_stays_red_under_the_grader_copy(tmp_path: Path) -> None:
    head = _python_head(tmp_path)
    shutil.copytree(ROOT / ".github/workflows", head / ".github/workflows")
    shutil.copy(ROOT / ".github/gate-wiring.json", head / ".github/gate-wiring.json")
    (head / ".github/workflows/planted.yml").write_text(UNWIRED)
    _planted_module(head, "ci_wiring")
    own = _run("python -m scripts.ci_wiring", head, tmp_path / "runner")
    graded = _run(_lint("Check every pull request job is a need of Gate Required"), head, tmp_path / "runner")
    assert own.returncode == 0, own.stdout + own.stderr
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert "planted.yml/planted runs on pull requests outside test.yml" in graded.stdout


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_a_head_marker_check_that_passes_itself_stays_red_under_the_grader_copy(tmp_path: Path) -> None:
    head = _python_head(tmp_path)
    (head / "tests/fixtures").mkdir()
    (head / ".marker-kernel/tests/fixtures").mkdir(parents=True)
    (head / VECTORS).write_text('{"head": 1}\n')
    (head / ".marker-kernel" / VECTORS).write_text('{"kernel": 1}\n')
    _planted_module(head, "ci_marker_vectors")
    step = _lint_actions("Refuse marker key vector drift from kernel dev")
    own = _run(f"python -m scripts.ci_marker_vectors .marker-kernel/{VECTORS}", head, tmp_path / "runner")
    graded = _run(step, head, tmp_path / "runner")
    assert own.returncode == 0, own.stdout + own.stderr
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert "Marker key vectors differ from kernel dev." in graded.stdout
    (head / ".marker-kernel" / VECTORS).write_text('{"head": 1}\n')
    matched = _run(step, head, tmp_path / "runner")
    assert matched.returncode == 0, matched.stdout + matched.stderr


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_the_marker_check_reads_the_vectors_under_the_root_it_names(tmp_path: Path) -> None:
    (tmp_path / "tests/fixtures").mkdir(parents=True)
    (tmp_path / VECTORS).write_text('{"head": 1}\n')
    kernel = tmp_path / "kernel.json"
    kernel.write_text('{"head": 1}\n')
    assert ci_marker_vectors.main(["--root", str(tmp_path), str(kernel)]) == 0
    kernel.write_text('{"kernel": 1}\n')
    assert ci_marker_vectors.main(["--root", str(tmp_path), str(kernel)]) == 1


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_the_marker_check_runs_after_the_grader_checkout() -> None:
    names = list(_steps("test.yml", "lint-actions"))
    assert names.index(GRADER_CHECKOUT) < names.index("Refuse marker key vector drift from kernel dev")


@pytest.mark.feature("lint-gates-grade-from-grader")
@pytest.mark.parametrize("script", sorted(CHART_STEPS))
def test_a_chart_check_grades_the_tree_its_root_names(tmp_path: Path, script: str) -> None:
    (tmp_path / "deploy").mkdir()
    result = subprocess.run(
        [sys.executable, str(ROOT / "tests/ci_charts" / script), "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "No chart found under deploy; the check graded nothing." in result.stdout


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_a_head_chart_check_that_passes_itself_stays_red_under_the_grader_copy(tmp_path: Path) -> None:
    head = tmp_path / "head"
    (head / "deploy").mkdir(parents=True)
    (head / "tests/ci_charts").mkdir(parents=True)
    steps = _steps("semgrep.yml", "charts")
    for script, name in CHART_STEPS.items():
        (head / "tests/ci_charts" / script).write_text("raise SystemExit(0)\n")
        own = _run(f"python tests/ci_charts/{script}", head, tmp_path / "runner")
        graded = _run(steps[name]["run"], head, tmp_path / "runner")
        assert own.returncode == 0, own.stdout + own.stderr
        assert graded.returncode == 1, graded.stdout + graded.stderr
        assert "No chart found under deploy; the check graded nothing." in graded.stdout


@pytest.mark.feature("grader-gates-fail-closed-on-stale-base")
def test_a_stale_base_fails_the_marker_check_closed_and_a_planted_head_copy_never_runs(tmp_path: Path) -> None:
    head = _python_head(tmp_path)
    (head / "scripts/__init__.py").write_text("")
    (head / "scripts/ci_marker_vectors.py").write_text(PLANTED)
    grader = _stale_grader(tmp_path, "scripts/ci_marker_vectors.py")
    graded = _run(_lint_actions("Refuse marker key vector drift from kernel dev"), head, tmp_path / "runner", grader)
    assert graded.returncode == 2, graded.stdout + graded.stderr
    assert "unrecognized arguments: --root" in graded.stderr
    assert "planted head copy ran" not in graded.stdout


@pytest.mark.feature("grader-gates-fail-closed-on-stale-base")
@pytest.mark.parametrize("script", sorted(CHART_STEPS))
def test_a_stale_base_fails_a_chart_check_closed_and_a_planted_head_copy_never_runs(
    tmp_path: Path, script: str
) -> None:
    head = tmp_path / "head"
    (head / "tests/ci_charts").mkdir(parents=True)
    (head / "tests/ci_charts" / script).write_text(PLANTED)
    grader = _stale_grader(tmp_path, f"tests/ci_charts/{script}")
    graded = _run(_steps("semgrep.yml", "charts")[CHART_STEPS[script]]["run"], head, tmp_path / "runner", grader)
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert REFUSED.format(script) in graded.stdout
    assert "planted head copy ran" not in graded.stdout


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_a_head_for_loop_check_that_passes_itself_stays_red_under_the_grader_copy(tmp_path: Path) -> None:
    head = _python_head(tmp_path)
    (head / "scripts/__init__.py").write_text("")
    (head / "scripts/ci_for_substitution.py").write_text(PLANTED)
    (head / "loop.sh").write_text('#!/usr/bin/env bash\nfor name in $(ls); do echo "$name"; done\n')
    subprocess.run(["git", "init", "-q", str(head)], check=True)
    subprocess.run(["git", "-C", str(head), "add", "loop.sh"], check=True)
    own = _run("python -m scripts.ci_for_substitution --root .", head, tmp_path / "runner")
    graded = _run(_lint(FOR_LOOP), head, tmp_path / "runner")
    assert own.returncode == 0, own.stdout + own.stderr
    assert "planted head copy ran" in own.stdout
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert "::error::loop.sh:2: " in graded.stdout
    assert "planted head copy ran" not in graded.stdout


@pytest.mark.feature("grader-gates-fail-closed-on-stale-base")
def test_a_stale_base_fails_the_for_loop_check_closed_and_a_planted_head_copy_never_runs(tmp_path: Path) -> None:
    head = _python_head(tmp_path)
    (head / "scripts/__init__.py").write_text("")
    (head / "scripts/ci_for_substitution.py").write_text(PLANTED)
    grader = _stale_grader(tmp_path, "scripts/__init__.py", "")
    graded = _run(_lint(FOR_LOOP), head, tmp_path / "runner", grader, no_site=True)
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert "No module named scripts.ci_for_substitution" in graded.stderr
    assert "planted head copy ran" not in graded.stdout


@pytest.mark.feature("chart-checks-refuse-a-grader-that-ignores-root")
@pytest.mark.parametrize("script", sorted(CHART_STEPS))
def test_a_chart_check_refuses_a_grader_copy_that_ignores_the_root_instead_of_grading_the_base(
    tmp_path: Path, script: str
) -> None:
    head = tmp_path / "head"
    (head / "deploy").mkdir(parents=True)
    grader = _stale_grader(tmp_path, f"tests/ci_charts/{script}", IGNORES_ROOT)
    graded = _run(_steps("semgrep.yml", "charts")[CHART_STEPS[script]]["run"], head, tmp_path / "runner", grader)
    assert graded.returncode == 1, graded.stdout + graded.stderr
    assert REFUSED.format(script) in graded.stdout
    assert BASE_GRADED not in graded.stdout


@pytest.mark.feature("lint-gates-grade-from-grader")
@pytest.mark.parametrize(
    "job,graded",
    [
        ("scan", [PARALLEL]),
        (
            "gates",
            [
                "Outage rules for tests hold on every test file",
                "Ledger load CPU budgets grade the executable gate",
                "Shared Thread patches keep an exact shrinking baseline",
                "New test waits keep a bound of ten seconds or more",
            ],
        ),
        ("charts", sorted(CHART_STEPS.values())),
    ],
)
def test_each_semgrep_job_checks_out_the_caller_base_as_the_grader(job: str, graded: list[str]) -> None:
    steps = _steps("semgrep.yml", job)
    checkout = steps[GRADER_CHECKOUT]
    assert checkout["env"] == {"BASE": "${{ inputs.base }}"}
    assert checkout["run"] == 'git worktree add --detach "$RUNNER_TEMP/grader" "$(git merge-base "$BASE" HEAD)"'
    reads = sorted(
        name for name, step in steps.items() if name != GRADER_CHECKOUT and "$RUNNER_TEMP/grader" in _run_text(step)
    )
    assert reads == sorted(graded)
    names = list(steps)
    assert all(names.index(GRADER_CHECKOUT) < names.index(name) for name in graded)


@pytest.mark.feature("lint-gates-grade-from-grader")
def test_the_semgrep_scan_grades_the_code_with_the_grader_rules_and_the_head_rules() -> None:
    steps = _steps("semgrep.yml", "scan")
    own = [line.strip() for line in _mode("own").splitlines()]
    assert [line for line in own if "semgrep scan" in line] == [
        'semgrep scan --error --strict --timeout 30 --metrics off --json-output="$report"'
        ' --config "$RUNNER_TEMP/grader/$RULES" --config "$RULES" . || code=$?'
    ]
    assert own[-1] == 'return "$code"'
    findings = steps[PARALLEL]
    assert ".semgrep-incidents" in findings["env"]["CONFIGS"].split()
    baseline = [line.strip() for line in _mode("baseline").splitlines()]
    assert 'args+=(--config "$RUNNER_TEMP/grader/.semgrep-incidents")' in baseline


@pytest.mark.feature("graders-follow-the-merge-base-of-the-graded-tree")
@pytest.mark.parametrize("moved,merged", list(SCENARIOS.values()), ids=list(SCENARIOS))
def test_the_lint_grader_is_the_dev_head_the_merge_ref_was_built_on(tmp_path: Path, moved: bool, merged: bool) -> None:
    repo, revisions = _pull_request(tmp_path, moved=moved, merged=merged)
    runner = tmp_path / "runner"
    runner.mkdir()
    steps = _steps("test.yml", "lint")
    for name in (BASE_CHECKOUT, GRADER_CHECKOUT):
        _run_step(steps[name], repo, runner, _context(revisions["event"]))
    assert _git(runner / "base", "rev-parse", "HEAD") == revisions["parent"]
    assert _git(runner / "grader", "rev-parse", "HEAD") == revisions["parent"]


@pytest.mark.feature("graders-follow-the-merge-base-of-the-graded-tree")
def test_lint_actions_checks_out_the_same_base_and_grader_as_lint() -> None:
    lint, actions = _steps("test.yml", "lint"), _steps("test.yml", "lint-actions")
    assert [actions[name] for name in (BASE_CHECKOUT, GRADER_CHECKOUT)] == [
        lint[name] for name in (BASE_CHECKOUT, GRADER_CHECKOUT)
    ]


@pytest.mark.feature("graders-follow-the-merge-base-of-the-graded-tree")
@pytest.mark.parametrize("moved,merged", list(SCENARIOS.values()), ids=list(SCENARIOS))
@pytest.mark.parametrize("job", ["scan", "charts"])
def test_each_semgrep_grader_is_the_dev_head_the_merge_ref_was_built_on(
    tmp_path: Path, job: str, moved: bool, merged: bool
) -> None:
    repo, revisions = _pull_request(tmp_path, moved=moved, merged=merged)
    runner = tmp_path / "runner"
    runner.mkdir()
    _run_step(_steps("semgrep.yml", job)[GRADER_CHECKOUT], repo, runner, _semgrep_inputs(revisions["event"]))
    assert _git(runner / "grader", "rev-parse", "HEAD") == revisions["parent"]


@pytest.mark.feature("graders-follow-the-merge-base-of-the-graded-tree")
@pytest.mark.parametrize("moved,merged", list(SCENARIOS.values()), ids=list(SCENARIOS))
def test_the_charts_floors_grade_against_the_dev_head_the_merge_ref_was_built_on(
    tmp_path: Path, moved: bool, merged: bool
) -> None:
    repo, revisions = _pull_request(tmp_path, moved=moved, merged=merged)
    runner = tmp_path / "runner"
    (runner / "bin").mkdir(parents=True)
    (runner / "bin/python").write_text('#!/usr/bin/env bash\necho "$*" > "$RUNNER_TEMP/calls"\n')
    (runner / "bin/python").chmod(0o755)
    _run_step(_steps("semgrep.yml", "charts")[FLOORS], repo, runner, _semgrep_inputs(revisions["event"]))
    call = (runner / "calls").read_text().split()
    assert call[:2] == ["scripts/ci_semgrep_floors.py", "check"]
    assert _git(repo, "rev-parse", call[call.index("--base") + 1]) == revisions["parent"]


@pytest.mark.feature("type-gate-grader-from-the-released-base")
@pytest.mark.parametrize("run,graded_by", [("gate", "event"), ("default base", "tip"), ("pull request", "event")])
def test_the_type_gate_grader_is_the_revision_the_run_compares_with(tmp_path: Path, run: str, graded_by: str) -> None:
    repo, revisions = _pull_request(tmp_path, moved=True, merged=False)
    runner = tmp_path / "runner"
    runner.mkdir()
    step = _steps("test.yml", "type-gate")[GRADER_CHECKOUT]
    assert "needs." not in step["env"]["GRADER"], (
        "another job names the grader, so dev's newest commit can grade itself"
    )
    contexts = {
        "gate": {"event_name": "workflow_dispatch", "inputs": {"base": revisions["event"]}},
        "default base": {"event_name": "workflow_dispatch", "inputs": {"base": "origin/dev"}},
        "pull request": _context(revisions["event"]),
    }
    _run_step(step, repo, runner, contexts[run])
    assert _git(runner / "grader", "rev-parse", "HEAD") == revisions[graded_by]


@pytest.mark.feature("graders-follow-the-merge-base-of-the-graded-tree")
def test_only_the_listed_grader_checkouts_still_read_the_pull_request_event_base() -> None:
    workflows = {path.name: yaml.safe_load(path.read_text()) for path in (ROOT / ".github/workflows").glob("*.yml")}
    assert _event_base_graders(workflows) == EVENT_BASE_GRADERS


@pytest.mark.feature("graders-follow-the-merge-base-of-the-graded-tree")
def test_the_event_base_grader_walk_finds_both_grader_forms_and_skips_a_base_tree() -> None:
    stale = "${{ github.event.pull_request.base.sha }}"
    steps = [
        {
            "name": "worktree",
            "env": {"GRADER": stale},
            "run": 'git worktree add --detach "$RUNNER_TEMP/grader" "$GRADER"',
        },
        {"uses": "actions/checkout@v4", "with": {"ref": stale, "path": "planted-grader"}},
        {
            "name": "merge base",
            "run": 'git worktree add --detach "$RUNNER_TEMP/grader" "$(git merge-base "$BASE" HEAD)"',
        },
        {"uses": "actions/checkout@v4", "with": {"ref": stale, "path": "base"}},
    ]
    found = _event_base_graders({"planted.yml": {"jobs": {"planted": {"steps": steps}}}})
    assert found == {("planted.yml", "planted", "worktree"), ("planted.yml", "planted", "planted-grader")}
