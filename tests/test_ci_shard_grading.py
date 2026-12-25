import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.ci_lab import expressions

pytestmark = pytest.mark.unit
PATTERN_DOWNLOAD = "./.workflow-revision/.github/actions/pattern-download"
SHARD_REPORTS = {
    "pattern": "durations-${{ matrix.python-version }}-*\nflakes-${{ matrix.python-version }}-*\n",
    "path": "shard-reports",
    "separate": True,
}


def _jobs():
    root = Path(__file__).resolve().parents[1]
    return yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]


def test_shard_graders_check_out_event_base_before_installing():
    steps = _jobs()["shard-check"]["steps"]
    checkout = steps[0]
    assert checkout["uses"] == "actions/checkout@v4"
    assert checkout["with"]["ref"] == (
        "${{ github.event_name == 'pull_request' && github.base_ref || github.event.merge_group.base_sha || "
        "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev' && (github.event.inputs.head || github.sha)"
        " || github.event.before || "
        "(inputs.base == 'origin/dev' && 'dev' || inputs.base) }}"
    )
    assert checkout["with"]["persist-credentials"] is False
    assert sum(step.get("uses", "").startswith("actions/checkout@") for step in steps) == 1


def test_shard_grader_never_restores_an_environment_written_by_head_tests():
    steps = _jobs()["shard-check"]["steps"]
    assert not any(step.get("uses", "").startswith("actions/cache") for step in steps)
    installs = [step for step in steps if step.get("name") == "Install grader dependencies"]
    assert not installs or [_as_python(step["run"]) for step in installs] == ['python -m pip install "pytest>=8.0"']
    assert not any(step.get("name") == "Use the test environment" for step in steps)


def test_head_collection_is_uploaded_once_per_interpreter_and_downloaded_as_data() -> None:
    jobs = _jobs()
    split = jobs["split"]["steps"]
    collect = next(step for step in split if step.get("name") == "Adopt latest dev durations")
    upload = next(step for step in split if step.get("name") == "Upload collected tests")
    assert "if" not in upload
    assert collect["run"].endswith(" --collected collected.json")
    assert "--shard" not in collect["run"]
    versions = jobs["split"]["strategy"]["matrix"]["python-version"]
    assert jobs["test-count"]["strategy"]["matrix"]["python-version"] == ["3.12"]
    assert jobs["unit"]["strategy"]["matrix"]["python-version"] == ["3.12"]
    assert versions == ["3.12"]
    assert upload["with"]["name"] == "collected-${{ matrix.python-version }}"
    assert upload["with"]["path"] == "collected.json"
    assert upload["with"]["if-no-files-found"] == "error"
    assert split.index(collect) < split.index(upload)
    steps = jobs["shard-check"]["steps"]
    download = next(step for step in steps if step.get("name") == "Download collected tests")
    check = next(step for step in steps if _as_python(step.get("run", "")).startswith("python -m tests.shard_check"))
    assert download["with"]["name"] == upload["with"]["name"]
    assert f"--collected {download['with']['path']}/collected.json" in check["run"]
    assert steps.index(download) < steps.index(check)


def test_shard_grading_keeps_head_data_separate_from_base_modules():
    steps = _jobs()["shard-check"]["steps"]
    commands = [_as_python(step.get("run", "")) for step in steps]
    commands = [command for command in commands if command.startswith("python -m tests.shard_")]
    commands = [
        command.replace("shard-reports/durations-*", "shard-durations/*").replace(
            "shard-reports/flakes-*", "shard-flakes/*"
        )
        for command in commands
    ]
    assert commands == [
        "python -m tests.shard_check shard-durations/*/durations.json --collected collected-data/collected.json $REUSED",
        'python -m tests.shard_summary --version "$PYTHON_VERSION" --durations shard-durations/*/durations.json \\\n'
        '  --collected collected-data/collected.json --plan "$PLAN" --flakes shard-flakes/*/flakes.jsonl $BRANCH_PLAN'
        ' | tee -a "$GITHUB_STEP_SUMMARY"\n',
        "python -m tests.shard_budget $REPORT shard-durations/*/durations.json",
    ]


def test_shard_grading_has_no_legacy_grader_and_no_base_branch_conditions():
    jobs = _jobs()
    steps = jobs["shard-check"]["steps"]
    names = [step.get("name", "") for step in steps]
    assert not any("legacy" in name for name in names)
    assert not any(step.get("uses", "").startswith("astral-sh/setup-uv") for step in steps)
    for job in ("split", "unit", "shard-check"):
        assert "base.ref" not in str(jobs[job])
        assert "'main'" not in str(jobs[job])


_ACTIONS_SHELLS = {None: ["bash", "-e"], "bash": ["bash", "--noprofile", "--norc", "-eo", "pipefail"]}


def _as_python(command):
    return re.sub(r"^python3 ", "python ", command)


def _run_summary_step(tmp_path, python_body, interpreter="python"):
    step = next(s for s in _jobs()["shard-check"]["steps"] if s.get("name") == "Summarize reused, ran and flaky tests")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "python"
    fake.write_text(f"#!/usr/bin/env bash\n{python_body}\n")
    fake.chmod(0o755)
    (bin_dir / "python3").symlink_to(fake)
    script = tmp_path / "step.sh"
    script.write_text(re.sub(r"^python3? ", f"{interpreter} ", step["run"], flags=re.M))
    summary = tmp_path / "summary.md"
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "GITHUB_STEP_SUMMARY": str(summary),
        "PYTHON_VERSION": "3.12",
        "PLAN": "plan.json",
    }
    result = subprocess.run(
        [*_ACTIONS_SHELLS[step.get("shell")], str(script)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result, summary.read_text() if summary.exists() else ""


@pytest.mark.parametrize("interpreter", ["python", "python3"])
def test_shard_summary_step_goes_red_when_the_summary_command_crashes(tmp_path, interpreter):
    result, _ = _run_summary_step(tmp_path, "echo 'No module named tests.shard_summary' >&2\nexit 1", interpreter)
    assert result.returncode != 0
    assert "No module named tests.shard_summary" in result.stderr


@pytest.mark.parametrize("interpreter", ["python", "python3"])
def test_shard_summary_step_passes_and_writes_a_normal_summary(tmp_path, interpreter):
    result, summary = _run_summary_step(tmp_path, "echo 'Ran 12 tests'", interpreter)
    assert result.returncode == 0
    assert "Ran 12 tests" in result.stdout
    assert "Ran 12 tests" in summary


@pytest.mark.parametrize("case", ["complete", "missing", "duplicate", "reused"])
def test_grouped_download_preserves_shard_integrity_without_installed_dependencies(tmp_path: Path, case: str) -> None:
    steps = _jobs()["shard-check"]["steps"]
    downloads = [
        step for step in steps if step.get("uses", "").startswith(("actions/download-artifact@", PATTERN_DOWNLOAD))
    ]
    assert [download["with"] for download in downloads] == [
        SHARD_REPORTS,
        SHARD_REPORTS,
        {"name": "reused-branch-${{ matrix.python-version }}", "path": "branch-plan"},
        {"name": "reused-branch-${{ matrix.python-version }}", "path": "branch-plan"},
    ]
    branch, branch_retry = downloads[2], downloads[3]
    assert branch["if"] == "needs.split.outputs.branch != '' && needs.split.outputs.branch != '0'"
    assert branch["continue-on-error"] is True
    assert branch_retry["if"] == steps[steps.index(branch_retry) - 1]["if"] == "steps.branch-plan.outcome == 'failure'"
    first, retry = downloads[0], downloads[1]
    assert first["continue-on-error"] is True
    assert retry["if"] == f"steps.{first['id']}.outcome == 'failure'"
    assert "continue-on-error" not in retry
    assert "if" not in first
    wait = steps[steps.index(retry) - 1]
    assert wait["if"] == retry["if"]
    assert wait["run"].splitlines()[-1] == "sleep 30"
    require = next(step for step in steps if step.get("name") == "Require every planned shard report")
    assert steps.index(first) < steps.index(retry) < steps.index(require)
    assert not any(step.get("name") == "Install grader dependencies" for step in steps)
    prefetch = next(step for step in steps if "python -m scripts.ci_gate_shards" in step.get("run", ""))
    collected = next(step for step in steps if step.get("name") == "Download collected tests")
    reused = next(step for step in steps if step.get("name") == "Download the tests this run reuses")
    assert reused["if"] == "needs.split.outputs.reused != '' && needs.split.outputs.reused != '0'"
    assert steps.index(collected) < steps.index(reused) < steps.index(prefetch) < steps.index(first)
    reports = tmp_path / "shard-reports"
    for index, nodeids in enumerate(
        (["suite::a"], ["suite::a", "suite::b"] if case == "duplicate" else ["suite::b"]), 1
    ):
        if case == "missing" and index == 2:
            continue
        directory = reports / f"durations-3.12-{index}"
        directory.mkdir(parents=True)
        (directory / "durations.json").write_text(json.dumps(dict.fromkeys(nodeids, 0.1)))
        (directory / "durations.sha256").write_text("a" * 64)
    collection = tmp_path / collected["with"]["path"]
    collection.mkdir()
    collected_ids = ["suite::a", "suite::b", *(["suite::reused"] if case == "reused" else [])]
    (collection / "collected.json").write_text(json.dumps(collected_ids))
    if case == "reused":
        plan = tmp_path / reused["with"]["path"]
        plan.mkdir()
        (plan / "reused-tests.json").write_text(json.dumps({"tests": ["suite::reused"]}))
    command = [
        sys.executable,
        "-S",
        "-m",
        "tests.shard_check",
        *(str(path) for path in sorted(reports.glob("durations-*/durations.json"))),
        "--collected",
        str(tmp_path / "collected-data/collected.json"),
    ]
    if case == "reused":
        command.extend(["--reused", str(tmp_path / "reused-plan/reused-tests.json")])
    result = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert result.returncode == (1 if case in {"missing", "duplicate"} else 0), result.stdout + result.stderr
    if case == "missing":
        assert "suite::b ran 0 times" in result.stdout
    elif case == "duplicate":
        assert "suite::a ran 2 times" in result.stdout
    else:
        assert "0 ran zero times or more than once" in result.stdout


@pytest.mark.feature("shard-report-downloads-use-the-closing-downloader")
def test_shard_reports_download_through_the_closing_downloader_from_the_workflow_revision() -> None:
    steps = _jobs()["shard-check"]["steps"]
    named = {step.get("name"): step for step in steps}
    revision = named["Take the download action from the workflow revision"]
    assert revision["shell"] == "bash"
    assert revision["run"].splitlines() == [
        'git fetch --no-tags --depth 1 origin "$GITHUB_SHA"',
        "mkdir -p .workflow-revision",
        'git archive "$GITHUB_SHA" .github/actions/pattern-download | tar -x -C .workflow-revision',
    ]
    first, retry = named["Download shard reports"], named["Download shard reports, attempt 2"]
    assert [(step["uses"], step["with"], step["timeout-minutes"]) for step in (first, retry)] == [
        (PATTERN_DOWNLOAD, SHARD_REPORTS, 1)
    ] * 2
    assert steps.index(revision) < steps.index(named["Wait for every planned shard"]) < steps.index(first)
    assert named["Set up Python ${{ matrix.python-version }}"]["uses"].startswith("actions/setup-python@")
    assert steps.index(named["Set up Python ${{ matrix.python-version }}"]) < steps.index(first)
    assert _jobs()["shard-check"]["strategy"]["matrix"]["python-version"] == ["3.12"]
    assert not [
        step
        for step in steps
        if step.get("uses", "").startswith("actions/download-artifact@") and "pattern" in step.get("with", {})
    ]


@pytest.mark.parametrize("module", ["shard_check", "shard_summary", "shard_budget"])
def test_shard_verifier_commands_run_with_only_system_python3(tmp_path, module):
    step = next(step for step in _jobs()["shard-check"]["steps"] if f"-m tests.{module} " in step.get("run", ""))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python3").symlink_to(sys.executable)
    (bin_dir / "tee").symlink_to("/usr/bin/tee")
    durations = tmp_path / "shard-reports/durations-3.12-1"
    durations.mkdir(parents=True)
    (durations / "durations.json").write_text(json.dumps({"suite::a": 0.1}))
    (durations / "durations.sha256").write_text("a" * 64)
    collection = tmp_path / "collected-data"
    collection.mkdir()
    (collection / "collected.json").write_text(json.dumps(["suite::a"]))
    flakes = tmp_path / "shard-reports/flakes-3.12-1"
    flakes.mkdir(parents=True)
    (flakes / "flakes.jsonl").write_text("")
    result = subprocess.run(
        ["/bin/bash", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={
            "PATH": str(bin_dir),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "PYTHON_VERSION": "3.12",
            "REUSED": "",
            "PLAN": "reused-plan/reused-tests.json",
            "REPORT": "",
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("missing", [None, "durations-3.12-1", "flakes-3.12-2"])
def test_downloaded_reports_check_needs_no_new_base_grader(tmp_path, missing):
    step = next(
        step for step in _jobs()["shard-check"]["steps"] if step.get("name") == "Require every planned shard report"
    )
    for kind in ("durations", "flakes"):
        for shard in (1, 2):
            name = f"{kind}-3.12-{shard}"
            if name != missing:
                (tmp_path / "shard-reports" / name).mkdir(parents=True)
    result = subprocess.run(
        ["/bin/bash", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={"PATH": os.defpath, "SHARDS": "[1,2]"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert (result.returncode == 0) == (missing is None), result.stdout + result.stderr
    if missing:
        assert missing in result.stdout + result.stderr


def test_a_downloaded_report_that_is_a_file_is_still_missing(tmp_path):
    step = next(
        step for step in _jobs()["shard-check"]["steps"] if step.get("name") == "Require every planned shard report"
    )
    reports = tmp_path / "shard-reports"
    reports.mkdir()
    (reports / "durations-3.12-4").mkdir()
    (reports / "flakes-3.12-4").write_text("not a report folder")
    result = subprocess.run(
        ["/bin/bash", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={"PATH": os.defpath, "SHARDS": "[4]"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert "Missing shard reports: flakes-3.12-4" in result.stdout


@pytest.mark.feature("red-unit-leg-hides-no-shard-check")
def test_a_red_planned_shard_leaves_the_reports_read_and_the_job_red(tmp_path: Path) -> None:
    steps = _jobs()["shard-check"]["steps"]
    named = {step.get("name"): step for step in steps}
    wait, closing = named["Wait for every planned shard"], steps[-1]
    assert wait["continue-on-error"] is True
    graded = [
        "Download shard reports",
        "Require every planned shard report",
        "Check every collected test ran in exactly one shard",
        "Check every shard's test time fits the Run tests deadline",
    ]
    for name in graded:
        assert steps.index(wait) < steps.index(named[name]) < steps.index(closing)
        assert wait["id"] not in str(named[name].get("if", "")), name
    assert closing["name"] == "Require every planned shard to pass"
    assert closing["if"] == f"${{{{ !cancelled() && steps.{wait['id']}.outcome != 'success' }}}}"
    assert "continue-on-error" not in closing
    result = subprocess.run(
        [*_ACTIONS_SHELLS[closing.get("shell")], "-c", closing["run"]],
        cwd=tmp_path,
        env={"PATH": os.defpath},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert "::error::" in result.stdout


@pytest.mark.feature("red-unit-leg-hides-no-shard-check")
@pytest.mark.parametrize(("outcome", "runs"), [("success", False), ("failure", True), ("skipped", True), ("", True)])
def test_the_closing_step_of_the_shard_check_runs_unless_every_shard_passed(outcome: str, runs: bool) -> None:
    closing = _jobs()["shard-check"]["steps"][-1]
    assert expressions.holds(closing["if"], {"steps.planned-shards.outcome": outcome}) is runs


@pytest.mark.feature("red-unit-leg-hides-no-shard-check")
def test_the_report_check_refuses_an_unknown_shard_plan(tmp_path: Path) -> None:
    steps = _jobs()["shard-check"]["steps"]
    require = next(step for step in steps if step.get("name") == "Require every planned shard report")
    result = subprocess.run(
        [*_ACTIONS_SHELLS[require.get("shell")], "-c", require["run"]],
        cwd=tmp_path,
        env={"PATH": os.defpath},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert "::error::No shard plan" in result.stdout
