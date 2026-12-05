import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit
_ROOT = Path(__file__).resolve().parents[1]


def _workflow():
    return yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())


def test_sonar_remains_required_during_promotion_trigger_rollout() -> None:
    workflow = _workflow()
    event = workflow[True]["pull_request"]
    assert set(event["branches"]) in ({"dev", "main"}, {"dev"})
    assert "paths" not in event
    assert "paths-ignore" not in event
    jobs = workflow["jobs"]
    assert "sonar" in jobs["gate-required"]["needs"]
    sonar = jobs["sonar"]
    assert sonar["needs"] == [
        "select",
        "reuse",
        "admission",
        "lab-verdict",
        "collect",
        "unit",
        "unit-selected",
        "sonar-prepare",
    ]
    assert sonar["if"] in (
        "${{ !cancelled() && (github.event_name != 'merge_group' || needs.reuse.outputs.reused != 'true') }}",
        "${{ !cancelled() && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && (github.event_name != 'merge_group' || needs.reuse.outputs.reused != 'true') }}",
        "${{ !cancelled() && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && github.event_name != 'merge_group' }}",
        "${{ !cancelled() && needs.select.result == 'success' && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && github.event_name != 'merge_group' }}",
        "${{ !cancelled() && needs.select.result == 'success' && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && github.event_name != 'merge_group' && needs.select.outputs.sonar != 'skip' }}",
        "${{ !cancelled() && needs.select.result == 'success' && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && github.event_name != 'merge_group' && needs.select.outputs.sonar != 'skip' && fromJSON(needs.lab-verdict.outputs.authoritative || '{}')['sonar'] != true }}",
    )
    assert not sonar.get("continue-on-error")
    gate = next(step for step in sonar["steps"] if step.get("name") == "SonarQube Quality Gate")
    assert "if" not in gate
    assert not gate.get("continue-on-error")
    assert jobs["lint"]["needs"] in (["reuse"], ["reuse", "admission"], ["reuse", "admission", "lab-verdict"])
    assert jobs["unit"]["needs"] == ["split", "select", "reuse", "admission", "lab-authority", "queue-order"]


@pytest.mark.feature("sonar-reads-the-reused-plan-after-test-count-uploads-it")
def test_sonar_runs_when_test_count_is_skipped_or_failed() -> None:
    """A status function in a job condition drops GitHub's implicit success check on its needs."""
    condition = _workflow()["jobs"]["sonar"]["if"]
    assert condition.startswith("${{ !cancelled() && ")
    assert "test-count" not in condition
    assert "collect" not in condition


@pytest.mark.feature("pr-sonar-acquires-runner-after-unit-coverage")
@pytest.mark.parametrize("producer", ["unit", "unit-selected"])
def test_pr_sonar_waits_for_each_coverage_producer(producer: str) -> None:
    assert producer in _workflow()["jobs"]["sonar"]["needs"]


@pytest.mark.feature("pr-sonar-acquires-runner-after-unit-coverage")
def test_pr_sonar_allows_the_inactive_coverage_producer_to_skip() -> None:
    condition = _workflow()["jobs"]["sonar"]["if"]
    assert condition.startswith("${{ !cancelled() && ")
    assert "unit" not in condition
    assert "success()" not in condition


@pytest.mark.feature("pr-sonar-acquires-runner-after-unit-coverage")
def test_pr_sonar_prepares_reused_coverage_beside_the_unit_producers() -> None:
    jobs = _workflow()["jobs"]
    prepare = jobs["sonar-prepare"]
    assert "collect" in prepare["needs"]
    assert not {"unit", "unit-selected"} & set(prepare["needs"])
    assert {"sonar-prepare", "unit", "unit-selected"} <= set(jobs["sonar"]["needs"])
    assert prepare["runs-on"] == jobs["sonar"]["runs-on"]
    for expression in (
        "github.event_name == 'pull_request'",
        "github.event.pull_request.head.repo.full_name == github.repository",
        "needs.select.result == 'success'",
        "needs.select.outputs.scope != 'none'",
        "needs.select.outputs.sonar != 'skip'",
    ):
        assert expression in prepare["if"]
    assert "['sonar'] != true" in prepare["if"]
    assert prepare["permissions"] == {"contents": "read"}


@pytest.mark.feature("pr-sonar-acquires-runner-after-unit-coverage")
def test_pr_sonar_carries_protected_coverage_only_in_the_preparation_job() -> None:
    jobs = _workflow()["jobs"]
    name = "Carry the pull request runs' coverage of the reused tests"
    carried = [step for step in jobs["sonar-prepare"]["steps"] if step.get("name") == name]
    assert len(carried) == 1
    assert carried[0]["env"]["GRADER"] == "${{ github.event.pull_request.base.sha }}"
    assert "python -m scripts.ci_branch_coverage" in carried[0]["run"]
    assert not any(step.get("name") == name for step in jobs["sonar"]["steps"])
    mint = next(step for step in jobs["sonar-prepare"]["steps"] if step.get("id") == "app-token")
    assert mint["with"]["permission-actions"] == "read"


@pytest.mark.feature("pr-sonar-acquires-runner-after-unit-coverage")
def test_pr_sonar_preparation_uploads_hidden_coverage_and_an_empty_completion_marker() -> None:
    import subprocess
    import tempfile

    steps = _workflow()["jobs"]["sonar-prepare"]["steps"]
    mark = next(step for step in steps if step.get("name") == "Mark carried coverage ready")
    upload = next(step for step in steps if (step.get("with") or {}).get("name") == "sonar-carried-coverage")
    assert upload["with"]["path"] == ".coverage-shards/"
    assert upload["with"]["include-hidden-files"] is True
    assert upload["with"]["if-no-files-found"] == "error"
    assert "if" not in mark and "if" not in upload
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run(["bash", "-euo", "pipefail", "-c", mark["run"]], cwd=directory, check=True)
        assert (Path(directory) / ".coverage-shards/.prepared").is_file()


@pytest.mark.feature("pr-sonar-acquires-runner-after-unit-coverage")
@pytest.mark.parametrize("result", ["success", "failure", "cancelled", "skipped", ""])
def test_pr_sonar_rejects_failed_preparation_before_downloading_coverage(result: str) -> None:
    import os
    import subprocess

    steps = _workflow()["jobs"]["sonar"]["steps"]
    guard = next(step for step in steps if step.get("name") == "Require prepared pull request coverage")
    download = next(step for step in steps if (step.get("with") or {}).get("name") == "sonar-carried-coverage")
    retry = next(step for step in steps if step.get("name") == "Download prepared pull request coverage, attempt 2")
    assert guard["env"] == {"PREPARATION_RESULT": "${{ needs.sonar-prepare.result }}"}
    assert guard["if"] == download["if"]
    assert download["continue-on-error"] is True
    assert "continue-on-error" not in retry
    assert retry["if"] == f"steps.{download['id']}.outcome == 'failure'"
    assert retry["with"] == download["with"]
    assert download["with"]["path"] == ".coverage-shards"
    assert steps.index(guard) < steps.index(download) < steps.index(retry)
    outcome = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", guard["run"]], env={**os.environ, "PREPARATION_RESULT": result}, check=False
    )
    assert (outcome.returncode == 0) == (result == "success")


@pytest.mark.feature("pr-sonar-acquires-runner-after-unit-coverage")
@pytest.mark.parametrize("present", [False, True])
def test_pr_sonar_requires_the_prepared_coverage_marker_before_arrivals(present: bool) -> None:
    import subprocess
    import tempfile

    steps = _workflow()["jobs"]["sonar"]["steps"]
    verify = next(step for step in steps if step.get("name") == "Verify prepared pull request coverage")
    arrivals = next(step for step in steps if step.get("name") == "Take each shard's coverage as it lands")
    assert steps.index(verify) < steps.index(arrivals)
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory) / ".coverage-shards"
        folder.mkdir()
        if present:
            (folder / ".prepared").touch()
        outcome = subprocess.run(["bash", "-euo", "pipefail", "-c", verify["run"]], cwd=directory, check=False)
        assert (outcome.returncode == 0) == present


@pytest.mark.feature("sonar-stage-budget-awaits-dev-analysis")
def test_stage_budget_waits_for_the_actual_dev_sonar_analysis() -> None:
    report = _workflow()["jobs"]["stage-budget"]
    assert {"sonar", "sonar-after-unit"} <= set(report["needs"])
    assert "always()" in report["if"]


@pytest.mark.feature("pr-sonar-acquires-runner-after-unit-coverage")
@pytest.mark.parametrize("preparation", ["success", "failure", "cancelled", "skipped"])
def test_required_gate_checks_preparation_when_it_runs(preparation: str) -> None:
    gate = _workflow()["jobs"]["gate-required"]
    needs: dict[str, Any] = {name: {"result": "skipped"} for name in gate["needs"]}
    for name in (
        "select",
        "collect",
        "test-count",
        "lint",
        "lint-actions",
        "type-gate",
        "docs",
        "semgrep",
        "sonar",
        "writer-lock",
        "unit-selected",
        "lab-verdict",
    ):
        needs[name] = {"result": "success"}
    needs["select"]["outputs"] = {"scope": "selected"}
    needs["sonar-prepare"] = {"result": preparation}
    outcome = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", gate["steps"][0]["run"]],
        env={**os.environ, "NEEDS": json.dumps(needs), "EVENT": "pull_request", "MUTATION": "false"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (outcome.returncode == 0) == (preparation in {"success", "skipped"}), outcome.stdout + outcome.stderr


@pytest.mark.feature("pr-sonar-acquires-runner-after-unit-coverage")
def test_required_gate_keeps_the_off_pr_preparation_skip() -> None:
    script = _workflow()["jobs"]["gate-required"]["steps"][0]["run"]
    needs = {
        "unit": {"result": "success"},
        "lint": {"result": "success"},
        "sonar": {"result": "success"},
        "sonar-prepare": {"result": "skipped"},
    }
    outcome = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        env={**os.environ, "NEEDS": json.dumps(needs), "EVENT": "push", "MUTATION": "false"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert outcome.returncode == 0, outcome.stdout + outcome.stderr


def test_sonar_gives_dev_push_runs_ninety_minutes_and_keeps_sixty_elsewhere() -> None:
    assert (
        _workflow()["jobs"]["sonar"]["timeout-minutes"]
        == "${{ github.event_name == 'push' && github.ref == 'refs/heads/dev' && 90 || 60 }}"
    )


def test_sonar_restores_no_cache_since_the_runner_image_carries_the_downloads():
    steps = _workflow()["jobs"]["sonar"]["steps"]
    assert not any(step.get("uses", "").startswith("actions/cache") for step in steps)
    assert not any("Restore" in step.get("name", "") for step in steps)


def test_sonar_scans_with_the_pinned_scanner_version():
    sonar = _workflow()["jobs"]["sonar"]
    scan = next(step for step in sonar["steps"] if step.get("name") == "SonarQube Scan")
    assert sonar["env"]["SONAR_SCANNER_VERSION"]
    assert "$SONAR_SCANNER_VERSION" in scan["run"]


@pytest.mark.parametrize("sonar", ["success", "failure", "skipped", "cancelled", "pending"])
def test_required_gate_rejects_unsuccessful_sonar(sonar):
    step = _workflow()["jobs"]["gate-required"]["steps"][0]
    needs = {"unit": {"result": "success"}, "lint": {"result": "success"}, "sonar": {"result": sonar}}
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env=dict(os.environ, NEEDS=json.dumps(needs)),
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (sonar == "success"), result.stdout + result.stderr
    if result.returncode:
        assert "::error::" in result.stdout


@pytest.mark.parametrize("selection", ["cancelled", "failure"])
@pytest.mark.parametrize("scope", ["", "selected", "full", "none"])
def test_required_gate_names_selection_failure_before_downstream_coverage(selection, scope):
    jobs = _workflow()["jobs"]
    needs = {job: {"result": "skipped"} for job in jobs["gate-required"]["needs"]}
    needs["select"] = {"result": selection, "outputs": {"scope": scope}}
    needs["sonar"] = {"result": "failure"}
    result = subprocess.run(
        ["bash", "-e", "-c", jobs["gate-required"]["steps"][0]["run"]],
        env=dict(os.environ, NEEDS=json.dumps(needs), EVENT="pull_request", MUTATION="false"),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"::error::Test selection {selection};" in result.stdout
    assert "Every gate required for this event" not in result.stdout


@pytest.mark.parametrize(
    ("selection", "event", "admission", "expected"),
    [
        ("cancelled", "pull_request", "skipped", False),
        ("failure", "pull_request", "skipped", False),
        ("skipped", "pull_request", "skipped", False),
        ("success", "pull_request", "skipped", True),
        ("success", "push", "skipped", True),
        ("success", "workflow_dispatch", "success", True),
        ("success", "workflow_dispatch", "failure", False),
        ("success", "merge_group", "skipped", False),
    ],
)
def test_sonar_requires_successful_selection_before_looking_for_unit_coverage(selection, event, admission, expected):
    expression = _workflow()["jobs"]["sonar"]["if"].removeprefix("${{").removesuffix("}}")
    for token, value in {
        "!cancelled()": "'false' != 'true'",
        "fromJSON(needs.lab-verdict.outputs.authoritative || '{}')['sonar'] != true": "'' != 'true'",
        "needs.select.result": f"'{selection}'",
        "github.event_name": f"'{event}'",
        "needs.admission.result": f"'{admission}'",
    }.items():
        expression = expression.replace(token, value)
    result = subprocess.run(["bash", "-c", f"[[ {expression} ]]"], capture_output=True, text=True)
    assert result.returncode in (0, 1), result.stdout + result.stderr
    assert (result.returncode == 0) == expected, result.stdout + result.stderr


def _queued_step():
    steps = _workflow()["jobs"]["sonar"]["steps"]
    return next(step for step in steps if step.get("id") == "queued")


@pytest.mark.parametrize(
    ("head_ref", "later", "args"),
    [
        (
            "refs/heads/gh-readonly-queue/dev/pr-1630-f5eb044a8d0c2b1e3f4a5b6c7d8e9f0a1b2c3d4e",
            "ccc",
            "-Dsonar.pullrequest.key=1630 -Dsonar.pullrequest.branch=ci-323133-0078 -Dsonar.pullrequest.base=dev",
        ),
        (
            "refs/heads/gh-readonly-queue/dev/pr-1630-f5eb044a8d0c2b1e3f4a5b6c7d8e9f0a1b2c3d4e",
            "bbb",
            "-Dsonar.pullrequest.key=1630 -Dsonar.pullrequest.branch=pr-1630 -Dsonar.pullrequest.base=dev",
        ),
        ("refs/heads/dev", "ccc", None),
    ],
    ids=["one-branch-holds-the-head", "two-branches-share-the-head", "not-a-queue-ref"],
)
def test_queued_merges_are_analysed_as_their_pull_request(tmp_path, head_ref, later, args):
    steps = _workflow()["jobs"]["sonar"]["steps"]
    step = _queued_step()
    scan = next(s for s in steps if s.get("name") == "SonarQube Scan")
    assert step["if"] == "github.event_name == 'merge_group'"
    assert "pull-requests" not in _workflow()["jobs"]["sonar"]["permissions"]
    assert "GH_TOKEN" not in step["env"]
    assert steps.index(step) < steps.index(scan)
    assert scan["env"]["ARGS"] == "${{ steps.queued.outputs.args || steps.dispatched.outputs.args }}"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text(
        "#!/usr/bin/env bash\n"
        '[[ "$1" == ls-remote && "$*" == *origin* ]] || exit 1\n'
        'if [[ "$*" == *refs/pull/1630/head* ]]; then printf "bbb\\trefs/pull/1630/head\\n"; exit; fi\n'
        '[[ "$*" == *--heads* ]] || exit 1\n'
        f'printf "aaa\\trefs/heads/dev\\nbbb\\trefs/heads/ci-323133-0078\\n{later}\\trefs/heads/later\\n"\n'
    )
    git.chmod(0o755)
    output = tmp_path / "output"
    output.write_text("")
    env = dict(
        os.environ,
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        GITHUB_REPOSITORY="owner/repo",
        GITHUB_OUTPUT=str(output),
        HEAD_REF=head_ref,
        BASE_REF="refs/heads/dev",
    )
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env=env, capture_output=True, text=True)
    if args is None:
        assert result.returncode != 0
        assert output.read_text() == ""
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert output.read_text() == f"args={args}\n"


@pytest.mark.parametrize(
    ("ref_name", "args"),
    [
        (
            "diffcheck/plant-1",
            "-Dsonar.pullrequest.key=dispatch-diffcheck-plant-1 -Dsonar.pullrequest.branch=diffcheck/plant-1 -Dsonar.pullrequest.base=dev",
        ),
        (
            "feature-x",
            "-Dsonar.pullrequest.key=dispatch-feature-x -Dsonar.pullrequest.branch=feature-x -Dsonar.pullrequest.base=dev",
        ),
        (
            "a/b/c",
            "-Dsonar.pullrequest.key=dispatch-a-b-c -Dsonar.pullrequest.branch=a/b/c -Dsonar.pullrequest.base=dev",
        ),
    ],
)
def test_dispatched_runs_are_analysed_as_a_pull_request_into_dev(tmp_path, ref_name, args):
    steps = _workflow()["jobs"]["sonar"]["steps"]
    step = next(s for s in steps if s.get("id") == "dispatched")
    scan = next(s for s in steps if s.get("name") == "SonarQube Scan")
    assert step["if"] == "github.event_name == 'workflow_dispatch' && github.ref_name != 'dev'"
    assert step["env"] == {"REF_NAME": "${{ github.ref_name }}"}
    assert steps.index(step) < steps.index(scan)
    output = tmp_path / "output"
    output.write_text("")
    env = dict(os.environ, GITHUB_OUTPUT=str(output), REF_NAME=ref_name)
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text() == f"args={args}\n"


def test_secret_detection_includes_all_tracked_text_and_hidden_configuration():
    properties = dict(
        line.split("=", 1)
        for line in (_ROOT / "sonar-project.properties").read_text().splitlines()
        if line and not line.startswith("#")
    )
    assert properties["sonar.text.activate"] == "true"
    assert properties["sonar.text.inclusions.activate"] == "true"
    assert properties["sonar.text.inclusions"] == "**/*"
    assert properties["sonar.scanner.excludeHiddenFiles"] == "false"
    assert properties["sonar.sources"] == "."
    assert "tests/**" in properties["sonar.exclusions"].split(",")
    assert ".git/**" in properties["sonar.exclusions"].split(",")


def test_sonar_skips_the_coverage_files_its_job_writes_into_the_checkout() -> None:
    properties = dict(
        line.split("=", 1)
        for line in (_ROOT / "sonar-project.properties").read_text().splitlines()
        if line and not line.startswith("#")
    )
    excluded = set(properties["sonar.exclusions"].split(","))
    assert {"coverage.xml", "lcov.info", "sonar-scope.txt", ".coverage-shards/**"} <= excluded
    assert properties["sonar.python.coverage.reportPaths"] == "coverage.xml"
    assert properties["sonar.javascript.lcov.reportPaths"] == "lcov.info"


@pytest.mark.parametrize(
    ("paths", "mark"),
    [
        (["tests/test_a.py", "tests/registry/FLOORS.json"], "skip"),
        (["tests/test_a.py", "scripts/a.py"], "run"),
        (["scripts/a.py", "tests/test_a.py"], "run"),
        (["docs/tests/a.md"], "run"),
        ([], "run"),
    ],
)
def test_selection_marks_sonar_skip_only_when_every_changed_path_is_under_tests(tmp_path, paths, mark):
    [step] = [step for step in _workflow()["jobs"]["select"]["steps"] if step.get("id") == "select"]
    lines = step["run"].splitlines()
    start = next(index for index, line in enumerate(lines) if "diff --no-ext-diff" in line)
    end = next(index for index, line in enumerate(lines) if line.startswith('echo "sonar=$sonar"'))
    git = tmp_path / "bin" / "git"
    git.parent.mkdir()
    if paths:
        git.write_text("#!/usr/bin/env bash\nprintf '%s\\0' " + " ".join(f"'{path}'" for path in paths) + "\n")
    else:
        git.write_text("#!/usr/bin/env bash\n")
    git.chmod(0o755)
    output = tmp_path / "output"
    env = dict(
        os.environ,
        PATH=f"{git.parent}:{os.environ['PATH']}",
        GITHUB_OUTPUT=str(output),
        GITHUB_WORKSPACE=str(tmp_path),
        RUNNER_TEMP=str(tmp_path),
    )
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", "\n".join(lines[start : end + 1])], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text() == f"sonar={mark}\n"
