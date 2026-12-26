import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.swarm import run_wait

ROOT = Path(__file__).resolve().parents[1]
JOBS = ("branch-dead-code", "branch-own-rules")
DEAD_CODE = "Name new dead code in hooks and scripts"
OWN_RULES = "Name new findings of our own rules"
HOLD = "Hold the landing on a new finding"


def _jobs() -> dict[str, Any]:
    jobs: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())["jobs"]
    return jobs


def _step(job: str, name: str) -> dict[str, Any]:
    return next(step for step in _jobs()[job]["steps"] if step.get("name") == name)


def _run(tmp_path: Path, job: str, name: str) -> tuple[subprocess.CompletedProcess[str], str]:
    summary = tmp_path / "summary.md"
    env = {
        **os.environ,
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_WORKSPACE": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(summary),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
    }
    script = _step(job, name)["run"]
    ran = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    return ran, summary.read_text()


def _held(tmp_path: Path) -> bool:
    output = tmp_path / "output"
    return output.exists() and output.read_text() == "held=true\n"


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize("name", JOBS)
def test_a_static_job_of_the_type_proof_fails_only_in_the_step_that_holds_a_finding(name: str) -> None:
    jobs = _jobs()
    job = jobs[name]
    assert job["if"] == jobs["branch-type-gate"]["if"] == "inputs.proof == 'type-gate'"
    *graded, hold = job["steps"]
    assert [step.get("continue-on-error") for step in graded] == [True] * len(graded)
    assert graded[-1]["timeout-minutes"] == 3
    assert hold == {"name": HOLD, "if": f"steps.{graded[-1]['id']}.outputs.held == 'true'", "run": "exit 1"}
    assert hold["name"] == run_wait.HOLD_STEP
    assert name in run_wait.STATIC_JOBS
    assert job["timeout-minutes"] == 5
    assert "needs" not in job
    assert "needs" not in jobs["branch-type-gate"]
    assert not [other for other, body in jobs.items() if name in str(body.get("needs", ""))]


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize("name", JOBS)
def test_a_static_job_of_the_type_proof_fetches_down_to_the_merge_base_and_grades_with_the_copy_of_dev(
    tmp_path: Path, name: str
) -> None:
    assert _jobs()[name]["steps"][0]["with"] == {"ref": "${{ github.sha }}"}
    origin, work, tools = tmp_path / "origin", tmp_path / "work", tmp_path / "bin"
    who = ["-c", "user.name=t", "-c", "user.email=t@t"]

    def git(tree: Path, *args: str) -> str:
        return subprocess.run(
            ["git", *who, "-C", str(tree), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    subprocess.run(["git", "init", "-q", "-b", "dev", str(origin)], check=True)
    git(origin, "commit", "-q", "--allow-empty", "-m", "older")
    git(origin, "commit", "-q", "--allow-empty", "-m", "base")
    base = git(origin, "rev-parse", "HEAD")
    git(origin, "switch", "-q", "-c", "task")
    for number in range(3):
        git(origin, "commit", "-q", "--allow-empty", "-m", f"own {number}")
    head = git(origin, "rev-parse", "HEAD")
    git(origin, "switch", "-q", "dev")
    git(origin, "commit", "-q", "--allow-empty", "-m", "newer")
    clone = ["git", "clone", "-q", "--depth=1", "--single-branch", "-b", "task", origin.as_uri(), str(work)]
    subprocess.run(clone, check=True)
    tools.mkdir()
    (tools / "gh").write_text(f'#!/usr/bin/env bash\necho "{base} 3"\n')
    (tools / "gh").chmod(0o755)
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path), "GITHUB_SHA": head}
    script = _step(name, "Check out dev's grader and the merge base with dev")["run"]
    env["GITHUB_REPOSITORY"] = "org/repo"
    subprocess.run(["bash", "-e", "-c", script], cwd=work, env=env, check=True)
    assert git(tmp_path / "grader", "log", "-1", "--format=%s") == "newer"
    assert git(tmp_path / "base", "rev-parse", "HEAD") == base
    assert git(work, "merge-base", base, "HEAD") == base


def _dead_code(tmp_path: Path, output: str, code: int) -> tuple[subprocess.CompletedProcess[str], str]:
    grader = tmp_path / "grader/scripts"
    grader.mkdir(parents=True)
    (grader / "dead_code.py").write_text(f"print({output!r})\nraise SystemExit({code})\n")
    return _run(tmp_path, "branch-dead-code", DEAD_CODE)


@pytest.mark.feature("type-proof-names-static-findings")
def test_new_dead_code_is_named_as_an_error_and_holds_the_job(tmp_path: Path) -> None:
    unused = "unused function 'planted' (60% confidence)"
    counted = "scripts/a.py has 1 unused names; the base holds 0"
    output = f"1 files hold dead code, 0 on the base, 2 errors\n::error::{counted}\n::error::scripts/a.py:3: {unused}"
    ran, summary = _dead_code(tmp_path, output, 1)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.splitlines()[1:] == [
        f"::error file=scripts/a.py,title=dead-code::dead-code: {counted}",
        f"::error file=scripts/a.py,line=3,title=dead-code::scripts/a.py:3: dead-code: {unused}",
    ]
    assert summary == f"### Dead code\n- dead-code: {counted}\n- dead-code: scripts/a.py:3: {unused}\n"
    assert _held(tmp_path)


@pytest.mark.feature("type-proof-names-static-findings")
def test_a_head_with_no_new_dead_code_names_none(tmp_path: Path) -> None:
    ran, summary = _dead_code(tmp_path, "3 files hold dead code, 3 on the base, 0 errors", 0)
    assert (ran.returncode, summary) == (0, "### Dead code\nNo new unused name.\n")
    assert "::warning" not in ran.stdout + ran.stderr
    assert "::error" not in ran.stdout + ran.stderr
    assert not _held(tmp_path)


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize(
    "output",
    ["", "::error::vulture cannot parse every graded file in head; its error is above"],
    ids=["silent", "refused"],
)
def test_a_dead_code_check_that_breaks_says_so_and_holds_nothing(tmp_path: Path, output: str) -> None:
    ran, summary = _dead_code(tmp_path, output, 1)
    assert (ran.returncode, summary) == (0, "### Dead code\nThe check did not grade this head.\n")
    assert "::warning title=dead-code::" in ran.stderr
    assert "::error" not in ran.stdout + ran.stderr
    assert not _held(tmp_path)


def _own_rules(tmp_path: Path, results: list[dict[str, Any]] | None, code: int) -> tuple[Any, str]:
    scripts = tmp_path / "grader/.github/scripts"
    scripts.mkdir(parents=True)
    report = "" if results is None else json.dumps({"results": results, "errors": []})
    (scripts / "semgrep-parallel.sh").write_text(
        f"[[ $1 == baseline && -n $BASE ]] || exit 9\ncat > \"$RUNNER_TEMP/semgrep.json\" <<'R'\n{report}\nR\nexit {code}\n"
        if report
        else f"exit {code}\n"
    )
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(tmp_path / "base")]
    subprocess.run(["git", "init", "-q", str(tmp_path / "base")], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    return _run(tmp_path, "branch-own-rules", OWN_RULES)


def _finding(rule: str) -> dict[str, Any]:
    return {
        "check_id": f"home.runner._work._temp.grader..semgrep-incidents.{rule}",
        "path": "scripts/a.py",
        "start": {"line": 7},
        "extra": {"message": "Say why\n  in words."},
    }


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize("code", [1, 2])
def test_a_new_finding_of_our_own_rules_is_named_once_and_holds_the_job(tmp_path: Path, code: int) -> None:
    ran, summary = _own_rules(tmp_path, [_finding("planted-rule"), _finding("planted-rule")], code)
    assert ran.returncode == 0, ran.stderr
    named = "scripts/a.py:7: planted-rule: Say why in words."
    assert ran.stdout.splitlines() == [f"::error file=scripts/a.py,line=7,title=planted-rule::{named}"]
    assert summary == f"### Our own Semgrep rules\n- {named}\n"
    assert _held(tmp_path)


@pytest.mark.feature("type-proof-names-static-findings")
def test_a_head_with_no_new_finding_names_none(tmp_path: Path) -> None:
    ran, summary = _own_rules(tmp_path, [], 0)
    assert (ran.returncode, summary) == (0, "### Our own Semgrep rules\nNo new finding.\n")
    assert "::warning" not in ran.stdout + ran.stderr
    assert not _held(tmp_path)


@pytest.mark.feature("type-proof-names-static-findings")
def test_a_scan_that_breaks_says_so_and_holds_nothing(tmp_path: Path) -> None:
    ran, summary = _own_rules(tmp_path, None, 2)
    assert (ran.returncode, summary) == (0, "### Our own Semgrep rules\nThe scan did not grade this head.\n")
    assert "::warning title=own-rules::" in ran.stderr
    assert not _held(tmp_path)


@pytest.mark.feature("type-proof-names-static-findings")
def test_the_scan_reads_both_folders_of_our_own_rules_from_the_copy_of_dev() -> None:
    env = _step("branch-own-rules", OWN_RULES)["env"]
    assert env["CONFIGS"] == "${{ runner.temp }}/grader/.semgrep"
    script = (ROOT / ".github/scripts/semgrep-parallel.sh").read_text()
    assert 'args+=(--config "$RUNNER_TEMP/grader/.semgrep-incidents")' in script
