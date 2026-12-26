import ast
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/test.yml"
SAME_REPO = {
    "github.event_name": "pull_request",
    "github.base_ref": "dev",
    "github.event.pull_request.head.repo.full_name": "o/r",
    "github.repository": "o/r",
}


def _jobs() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def _step(job: str, name: str) -> dict:
    return next(step for step in _jobs()[job]["steps"] if step.get("name") == name)


def _truth(node: ast.AST) -> bool:
    if isinstance(node, ast.BoolOp):
        values = [_truth(value) for value in node.values]
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.Compare):
        (operator,), (right,) = node.ops, node.comparators
        equal = node.left.value == right.value
        return equal if isinstance(operator, ast.Eq) else not equal
    raise AssertionError(f"cannot evaluate {ast.dump(node)}")


def _evaluate(expression: str, values: dict) -> bool:
    python = re.sub(
        r"\b(?:github|steps|needs|matrix)(?:\.[\w-]+)+", lambda m: repr(values.get(m.group(0), "")), expression
    )
    return _truth(ast.parse(python.replace("&&", " and ").replace("||", " or "), mode="eval").body)


def test_every_leg_is_named_by_plain_digits():
    jobs = _jobs()
    assert jobs["unit"]["env"]["LEG"] == "${{ matrix.shard }}"
    assert all(isinstance(shard, int) for shard in jobs["unit"]["strategy"]["matrix"]["shard"])


def test_the_writer_plugins_load_on_the_command_line_with_their_folders():
    run = _step("unit", "Run tests")
    assert "-p tests.pass_record" in run["run"]
    assert "pass_record" not in run["env"]["PYTEST_ADDOPTS"]
    assert "ci-results" in run["env"]["CI_RESULTS"]
    assert _evaluate(
        run["env"]["CI_RESULTS"].removeprefix("${{ ").split(" && format(")[0],
        {
            **SAME_REPO,
            "matrix.python-version": "3.12",
        },
    )


@pytest.mark.feature("branch-record-upload-readiness")
def test_no_unit_shard_uploads_a_branch_record() -> None:
    steps = [step for job in ("unit", "unit-rerun") for step in _jobs()[job]["steps"]]
    uploads = [str(step["with"]["name"]) for step in steps if str(step.get("uses", "")).endswith("retry-upload")]
    assert uploads
    assert not [name for name in uploads if name.startswith(("branch-record", "branch-coverage"))]


def _planner_repo(tmp_path: Path, filter_copy: str) -> Path:
    workspace = tmp_path / "workspace"
    files = {
        ".github/scripts/pypi-retry.sh": "exit 0\n",
        "scripts/__init__.py": "",
        "scripts/ci_budget/__init__.py": "",
        "scripts/ci_budget/rate_limit.py": "print('2026-10-27T00:00:00Z')\n",
        "scripts/ci_test_plan.py": (
            "import os\nopen(os.environ['GITHUB_OUTPUT'], 'a').write(f\"reused={os.environ['FAKE_REUSED']}\\n\")\n"
        ),
        "tests/__init__.py": "",
    }
    if filter_copy:
        files[filter_copy] = ""
    for name, text in files.items():
        (workspace / name).parent.mkdir(parents=True, exist_ok=True)
        (workspace / name).write_text(text)
    git = ["git", "-C", str(workspace), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "grader"], check=True)
    return workspace


def _plan(
    tmp_path: Path,
    event: str = "workflow_dispatch",
    reused: str = "3",
    bash_env: str = "",
    filter_copy: str = "scripts/reused_coverage.py",
) -> str:
    workspace = _planner_repo(tmp_path, filter_copy)
    runner = tmp_path / "runner"
    runner.mkdir()
    env = {
        **os.environ,
        "RUNNER_TEMP": str(runner),
        "GITHUB_WORKSPACE": str(workspace),
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ID": "99",
        "GITHUB_SHA": "c" * 40,
        "GRADER": "HEAD",
        "PYTHON_PATH": sys.executable,
        "HOME": str(tmp_path),
        "FAKE_REUSED": reused,
    }
    if bash_env:
        (tmp_path / "bash_env").write_text(bash_env)
        env["BASH_ENV"] = str(tmp_path / "bash_env")
    run = _step("collect", "Plan the tests whose inputs did not change")["run"]
    subprocess.run(["bash", "-e", "-c", run], cwd=workspace, env=env, check=True, capture_output=True)
    deadline = time.monotonic() + 30
    while not (runner / "plan.status").is_file() and time.monotonic() < deadline:
        time.sleep(0.05)
    log = (runner / "plan.log").read_text()
    assert (runner / "plan.status").read_text().strip() == "0", log
    return (runner / "plan-outputs.txt").read_text() + log


@pytest.mark.feature("test-run-reuses-dev-results-alone")
@pytest.mark.parametrize("event", ["merge_group", "workflow_dispatch"])
def test_the_plan_reuses_the_results_of_dev_alone(tmp_path: Path, event: str) -> None:
    assert _plan(tmp_path, event).splitlines()[0] == "reused=3"
    step = _step("collect", "Plan the tests whose inputs did not change")
    assert re.findall(r"-m (scripts\.ci_\w+_plan)\b", step["run"]) == ["scripts.ci_test_plan"]
    assert "branch" not in _jobs()["split"]["outputs"]


@pytest.mark.parametrize("filter_copy", ["scripts/reused_coverage.py", "tests/reused_coverage.py"])
def test_the_dev_plan_runs_with_the_reused_coverage_filter_in_either_package(tmp_path: Path, filter_copy: str) -> None:
    assert "reused=3" in _plan(tmp_path, filter_copy=filter_copy)


def test_a_grader_without_the_reused_coverage_filter_reuses_nothing(tmp_path: Path) -> None:
    outputs = _plan(tmp_path, filter_copy="")
    assert "The grader cannot carry reused tests' coverage into Sonar; every test runs." in outputs
    assert "reused=0" in outputs
    assert "reused=3" not in outputs


def test_a_reader_never_sees_the_plan_status_before_its_writer_finishes(tmp_path):
    slow_echo = 'echo() { [[ "${1:-}" =~ ^[0-9]+$ ]] && sleep 1; builtin echo "$@"; }\n'
    _plan(tmp_path, bash_env=slow_echo)


def test_the_planners_run_unbuffered_so_their_lines_reach_the_log_as_written():
    assert _step("collect", "Plan the tests whose inputs did not change")["env"]["PYTHONUNBUFFERED"] == "1"


@pytest.mark.wall_clock
@pytest.mark.parametrize("status", ["0", "3"])
def test_the_wait_prints_each_planner_line_while_the_planner_still_runs(tmp_path, status):
    runner, release = tmp_path / "runner", tmp_path / "release"
    runner.mkdir()
    (runner / "plan-outputs.txt").write_text("reused=0\n")
    script = f'echo planning; until [[ -f "{release}" ]]; do sleep 0.1; done; echo planned; echo {status} > "{runner}/plan.status"'
    with (runner / "plan.log").open("w") as log:
        planner = subprocess.Popen(["bash", "-c", script], stdout=log, stderr=subprocess.STDOUT)
    (runner / "plan.pid").write_text(str(planner.pid))
    env = {**os.environ, "RUNNER_TEMP": str(runner), "GITHUB_OUTPUT": str(tmp_path / "outputs")}
    run = _step("collect", "Wait for the test plan")["run"]
    wait = subprocess.Popen(["bash", "-e", "-c", run], env=env, stdout=subprocess.PIPE, text=True)
    lines: queue.Queue[str] = queue.Queue()
    threading.Thread(target=lambda: [lines.put(line) for line in wait.stdout], daemon=True).start()
    try:
        assert lines.get(timeout=20) == "planning\n"
        assert wait.poll() is None
    finally:
        release.touch()
    assert wait.wait(timeout=30) == int(status)
    planner.wait()
    assert lines.get(timeout=10) == "planned\n"
    assert (tmp_path / "outputs").read_text() == "reused=0\n"


@pytest.mark.parametrize(("reused", "deselects"), [("", False), ("0", False), ("3", True)])
def test_the_deselect_and_its_upload_run_only_when_the_dev_plan_reuses_a_test(reused: str, deselects: bool) -> None:
    for name in ("Deselect the reused tests", "Upload the deselected tests"):
        assert _evaluate(_step("collect", name)["if"], {"steps.plan.outputs.reused": reused}) is deselects
    download = _step("unit", "Download the tests this run reuses")
    assert _evaluate(download["if"], {"needs.split.outputs.reused": reused}) is deselects


@pytest.mark.feature("test-run-reuses-dev-results-alone")
def test_the_deselect_leaves_out_the_tests_of_the_dev_plan(tmp_path: Path) -> None:
    collected = ["tests/test_a.py::one", "tests/test_a.py::two", "tests/test_b.py::one"]
    runner = tmp_path / "runner"
    (runner / "planner/scripts").mkdir(parents=True)
    (runner / "planner/scripts/__init__.py").write_text("")
    (runner / "planner/scripts/dep_manifest.py").write_text((ROOT / "scripts/dep_manifest.py").read_text())
    (tmp_path / "reused-tests.json").write_text(json.dumps({"tests": collected[:2]}))
    (runner / "collected.json").write_text(json.dumps(collected))
    step = _step("collect", "Deselect the reused tests")
    assert step["env"]["DEV_PLAN"] == "${{ github.workspace }}/reused-tests.json"
    env = {
        **os.environ,
        "RUNNER_TEMP": str(runner),
        "PYTHON_PATH": sys.executable,
        "DEV_PLAN": str(tmp_path / "reused-tests.json"),
    }
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env, check=True, capture_output=True)
    assert json.loads((runner / "reused.json").read_text()) == {"tests": collected[:2], "files": ["tests/test_a.py"]}


@pytest.mark.feature("test-run-reuses-dev-results-alone")
def test_shard_check_grades_and_summarizes_the_dev_plan_alone() -> None:
    check = _step("shard-check", "Check every collected test ran in exactly one shard")
    assert check["env"]["REUSED"] == (
        "${{ hashFiles('reused-plan/reused-tests.json') != '' && '--reused reused-plan/reused-tests.json' || '' }}"
    )
    summary = _step("shard-check", "Summarize reused, ran and flaky tests")
    assert summary["env"] == {
        "PYTHON_VERSION": "${{ matrix.python-version }}",
        "PLAN": "reused-plan/reused-tests.json",
    }


def test_combine_adds_every_carried_branch_database_that_holds_data(tmp_path):
    shards = tmp_path / ".coverage-shards"
    (shards / "coverage-3.12-1").mkdir(parents=True)
    (shards / "coverage-3.12-1/.coverage").write_text("x")
    for name, text in ((".coverage", "x"), (".coverage.host.pid7.a", "x"), (".coverage.empty", "")):
        (shards / "branch-5/1-2").mkdir(parents=True, exist_ok=True)
        (shards / "branch-5/1-2" / name).write_text(text)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.txt"
    (bin_dir / "python").write_text(f'#!/usr/bin/env bash\necho "$*" >> {calls}\n')
    (bin_dir / "python").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    combine = ROOT / ".github/coverage/combine.sh"
    result = subprocess.run(
        ["bash", str(combine), "--downloaded", "1"], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    flattened = [line.split()[1] for line in calls.read_text().splitlines() if line.endswith(tuple("0123456789"))]
    assert sorted(flattened) == [
        ".coverage-shards/branch-5/1-2/.coverage",
        ".coverage-shards/branch-5/1-2/.coverage.host.pid7.a",
        ".coverage-shards/coverage-3.12-1/.coverage",
    ]


def test_sonar_takes_the_branch_coverage_only_for_a_selected_scope() -> None:
    arrivals = _step("sonar", "Take each shard's coverage as it lands")
    assert arrivals["env"]["SCOPE"] == "${{ needs.select.outputs.scope }}"
    take = _step("sonar", "Take each selected leg's latest branch coverage")
    assert take["if"] == "needs.select.outputs.scope == 'selected'"
    names = [step.get("name") for step in _jobs()["sonar"]["steps"]]
    assert names.index(arrivals["name"]) < names.index(take["name"]) < names.index("Merge shard coverage")


def test_sonar_takes_each_legs_newest_branch_coverage_over_an_older_uploaded_attempt(tmp_path: Path) -> None:
    shards = tmp_path / ".coverage-shards"
    for folder, text in (
        ("branch-coverage-3.12-1-2", "old"),
        ("durations-3.12-1-10", "new"),
        ("branch-coverage-3.12-2-1", "branch"),
        ("durations-3.12-2-2", "bundle"),
        ("coverage-3.12-2", "uploaded"),
        ("branch-coverage-3.12-3-2", "newer"),
        ("coverage-3.12-3", "older"),
        ("branch-coverage-3.12-4-1", "measured"),
        ("coverage-3.12-4", ""),
        ("branch-coverage-3.12-5-1", "kept"),
        ("branch-coverage-3.12-5-2", ""),
        ("branch-coverage-3.12-12-1", "twelve"),
    ):
        (shards / folder / "js-coverage").mkdir(parents=True)
        if text:
            (shards / folder / ".coverage").write_text(text)
    run = _step("sonar", "Take each selected leg's latest branch coverage")["run"]
    subprocess.run(["bash", "-e", "-c", run], cwd=tmp_path, check=True)
    legs = (1, 2, 3, 4, 5, 12)
    assert sorted(path.name for path in shards.iterdir()) == sorted(f"coverage-3.12-{leg}" for leg in legs)
    assert [(shards / f"coverage-3.12-{leg}/.coverage").read_text() for leg in legs] == [
        "new",
        "bundle",
        "newer",
        "measured",
        "kept",
        "twelve",
    ]
    assert (shards / "coverage-3.12-1/js-coverage").is_dir()


@pytest.mark.feature("pattern-downloads-keep-a-lone-artifact-where-its-reader-looks")
def test_sonar_takes_a_lone_selected_legs_coverage_from_the_bare_download_folder(tmp_path: Path) -> None:
    shards = tmp_path / ".coverage-shards"
    (shards / "js-coverage").mkdir(parents=True)
    (shards / ".coverage").write_text("lone")
    take = _step("sonar", "Take each selected leg's latest branch coverage")
    assert take["env"] == {"COUNT": "${{ needs.select.outputs.count }}"}
    subprocess.run(["bash", "-e", "-c", take["run"]], cwd=tmp_path, env={**os.environ, "COUNT": "1"}, check=True)
    assert [path.name for path in shards.iterdir()] == ["coverage-3.12-1"]
    assert (shards / "coverage-3.12-1/.coverage").read_text() == "lone"
    assert (shards / "coverage-3.12-1/js-coverage").is_dir()


@pytest.mark.feature("pattern-downloads-keep-a-lone-artifact-where-its-reader-looks")
def test_sonar_leaves_a_bare_download_at_the_folder_root_when_two_legs_were_selected(tmp_path: Path) -> None:
    shards = tmp_path / ".coverage-shards"
    shards.mkdir()
    (shards / ".coverage").write_text("bare")
    run = _step("sonar", "Take each selected leg's latest branch coverage")["run"]
    subprocess.run(["bash", "-e", "-c", run], cwd=tmp_path, env={**os.environ, "COUNT": "2"}, check=True)
    assert [path.name for path in shards.iterdir()] == [".coverage"]


@pytest.mark.feature("pattern-downloads-keep-a-lone-artifact-where-its-reader-looks")
def test_sonar_takes_a_lone_legs_newest_attempt_when_its_attempts_land_in_their_own_folders(tmp_path: Path) -> None:
    shards = tmp_path / ".coverage-shards"
    for attempt, text in ((1, "old"), (2, "new")):
        folder = shards / f"branch-coverage-3.12-1-{attempt}"
        folder.mkdir(parents=True)
        (folder / ".coverage").write_text(text)
    run = _step("sonar", "Take each selected leg's latest branch coverage")["run"]
    subprocess.run(["bash", "-e", "-c", run], cwd=tmp_path, env={**os.environ, "COUNT": "1"}, check=True)
    assert [path.name for path in shards.iterdir()] == ["coverage-3.12-1"]
    assert (shards / "coverage-3.12-1/.coverage").read_text() == "new"
