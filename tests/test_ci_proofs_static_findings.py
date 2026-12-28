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
CLOCK_RULE = ".semgrep-incidents/test-clock-read-at-load.yml"
WAIT_RULE = ".semgrep-incidents/test-wait-bound-under-ten-seconds.yml"
SONAR_RULES = {"S4828", "S5332", "S1313", "S5443", "S5042", "S2115", "S2068", "S2871"}
FULL_WAIT_STEP = "New test waits keep a bound of ten seconds or more"


def _jobs() -> dict[str, Any]:
    jobs: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())["jobs"]
    return jobs


def _step(job: str, name: str) -> dict[str, Any]:
    return next(step for step in _jobs()[job]["steps"] if step.get("name") == name)


def _run(tmp_path: Path, job: str, name: str) -> tuple[subprocess.CompletedProcess[str], str]:
    summary = tmp_path / "summary.md"
    env = {
        **os.environ,
        **{key: value for key, value in _step(job, name).get("env", {}).items() if "${{" not in value},
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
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
    return output.exists() and "held=true" in output.read_text().splitlines()


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize("name", JOBS)
def test_a_static_job_of_the_type_proof_fails_only_in_the_step_that_holds_a_finding(name: str) -> None:
    jobs = _jobs()
    job = jobs[name]
    assert job["if"] == jobs["branch-type-gate"]["if"] == "inputs.proof == 'type-gate'"
    *graded, hold = job["steps"]
    assert [step.get("continue-on-error") for step in graded] == [True] * len(graded)
    assert graded[-1]["timeout-minutes"] == 3
    condition = f"steps.{graded[-1]['id']}.outputs.held == 'true'"
    if name == "branch-own-rules":
        condition = f"always() && ({condition} || steps.static.outcome == 'failure')"
    assert hold == {"name": HOLD, "if": condition, "run": "exit 1"}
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
    jobs = _jobs()
    checkout = jobs[name]["steps"][0]
    assert checkout["with"] == {"ref": "${{ github.sha }}", "fetch-depth": 0}
    assert checkout["with"] == jobs["branch-type-gate"]["steps"][0]["with"]
    origin, work = tmp_path / "origin", tmp_path / "work"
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
    git(origin, "switch", "-q", "dev")
    git(origin, "commit", "-q", "--allow-empty", "-m", "newer")
    subprocess.run(["git", "clone", "-q", "-b", "task", origin.as_uri(), str(work)], check=True)
    git(work, "remote", "set-url", "origin", str(tmp_path / "unreachable"))
    env = {**os.environ, "RUNNER_TEMP": str(tmp_path)}
    script = _step(name, "Check out dev's grader and the merge base with dev")["run"]
    subprocess.run(["bash", "-e", "-c", script], cwd=work, env=env, check=True)
    assert git(tmp_path / "grader", "log", "-1", "--format=%s") == "newer"
    assert git(tmp_path / "base", "rev-parse", "HEAD") == base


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


def _own_rules(
    tmp_path: Path,
    results: list[dict[str, Any]] | None,
    code: int,
    changes: tuple[str, ...] = (),
    tests_report: str = "",
    tests_code: int = 0,
    reader: str = "",
) -> tuple[subprocess.CompletedProcess[str], str]:
    scripts = tmp_path / "grader/.github/scripts"
    scripts.mkdir(parents=True)
    (tmp_path / "grader/scripts").mkdir()
    (tmp_path / "grader/scripts/sonar_findings.py").write_text(reader)
    report = "" if results is None else json.dumps({"results": results, "errors": []})
    (scripts / "semgrep-parallel.sh").write_text(
        "echo 'Syntax error: node was unexpected' >&2\n"
        + (
            f"[[ $1 == baseline && -n $BASE ]] || exit 9\ncat > \"$RUNNER_TEMP/semgrep.json\" <<'R'\n{report}\nR\nexit {code}\n"
            if report
            else f"exit {code}\n"
        )
    )
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/semgrep").write_text(
        '#!/usr/bin/env bash\necho "$*" >> "$RUNNER_TEMP/calls"\n'
        'cat "$RUNNER_TEMP/tests-report" > "$RUNNER_TEMP/semgrep-tests.json"\n'
        f"exit {tests_code}\n"
    )
    (tmp_path / "bin/semgrep").chmod(0o755)
    (tmp_path / "tests-report").write_text(tests_report)
    for folder in ("grader/.semgrep-incidents", ".semgrep-incidents", "tests"):
        (tmp_path / folder).mkdir()
    for rule in (CLOCK_RULE, WAIT_RULE):
        (tmp_path / "grader" / rule).touch()
        (tmp_path / rule).touch()
    for name in ("tests/test_kept.py", "tests/test_gone.py"):
        (tmp_path / name).write_text("base\n")

    def git(*args: str) -> None:
        who = ["-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", *who, "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q")
    git("add", "tests")
    git("commit", "-q", "-m", "base")
    git("worktree", "add", "-q", "--detach", str(tmp_path / "base"))
    (tmp_path / "tests/test_gone.py").unlink()
    for name in changes:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("head\n")
    git("add", "tests", *changes)
    git("commit", "-q", "-m", "head")
    return _run(tmp_path, "branch-own-rules", OWN_RULES)


def _scanned(tmp_path: Path) -> list[str]:
    calls = tmp_path / "calls"
    return calls.read_text().splitlines() if calls.exists() else []


@pytest.mark.feature("test-clock-read-at-load-refused")
def test_the_type_proof_holds_changed_tests_to_the_rules_of_the_full_gate() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/semgrep.yml").read_text())
    full = next(step for step in workflow["jobs"]["gates"]["steps"] if "RULES" in step.get("env", {}))
    rules = _step("branch-own-rules", OWN_RULES)["env"]["TEST_RULES"]
    assert rules.split() == [*full["env"]["RULES"].split(), WAIT_RULE]
    assert CLOCK_RULE in rules.split()


@pytest.mark.feature("type-proof-refuses-short-test-waits")
def test_the_type_proof_holds_changed_tests_to_the_wait_rule_of_the_full_gate() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/semgrep.yml").read_text())
    full = next(step for step in workflow["jobs"]["gates"]["steps"] if step.get("name") == FULL_WAIT_STEP)
    rules = _step("branch-own-rules", OWN_RULES)["env"]["TEST_RULES"].split()
    assert rules[-1] == full["env"]["RULE"] == WAIT_RULE


@pytest.mark.feature("type-proof-refuses-short-test-waits")
def test_a_short_wait_in_a_changed_test_is_graded_against_the_merge_base_and_holds_the_job(tmp_path: Path) -> None:
    found = {**_finding("test-wait-bound-under-ten-seconds"), "path": "tests/test_new.py"}
    report = json.dumps({"results": [found], "errors": []})
    ran, _ = _own_rules(tmp_path, [], 0, changes=("tests/test_new.py",), tests_report=report, tests_code=1)
    assert "title=test-wait-bound-under-ten-seconds::tests/test_new.py:7:" in ran.stdout
    assert _held(tmp_path)
    (call,) = _scanned(tmp_path)
    assert f"--config {WAIT_RULE} --config {tmp_path}/grader/{WAIT_RULE} --baseline-commit" in call


@pytest.mark.feature("test-clock-read-at-load-refused")
def test_a_finding_in_a_changed_test_file_is_named_and_holds_the_job(tmp_path: Path) -> None:
    found = {**_finding("test-clock-read-at-load"), "path": "tests/test_new.py"}
    report = json.dumps({"results": [found], "errors": []})
    changes = ("tests/test_new.py", "scripts/a.py")
    ran, summary = _own_rules(tmp_path, [], 0, changes=changes, tests_report=report, tests_code=1)
    assert ran.returncode == 0, ran.stderr
    named = "tests/test_new.py:7: test-clock-read-at-load: Say why in words."
    assert ran.stdout.splitlines() == [f"::error file=tests/test_new.py,line=7,title=test-clock-read-at-load::{named}"]
    assert summary == f"### Our own Semgrep rules\n- {named}\n"
    assert _held(tmp_path)
    (call,) = _scanned(tmp_path)
    words = call.split()
    assert words[-1] == "tests/test_new.py"
    assert not {"scripts/a.py", "tests/test_kept.py", "tests/test_gone.py"} & set(words)
    assert f"--config {CLOCK_RULE} --config {tmp_path}/grader/{CLOCK_RULE} --config {WAIT_RULE}" in call
    assert {"--x-ignore-semgrepignore-files", "--baseline-commit"} <= set(words)


@pytest.mark.feature("test-clock-read-at-load-refused")
def test_a_branch_that_changes_no_test_file_scans_none(tmp_path: Path) -> None:
    ran, summary = _own_rules(tmp_path, [], 0, changes=("scripts/a.py",))
    assert (ran.returncode, summary) == (0, "### Our own Semgrep rules\nNo new finding.\n")
    assert _scanned(tmp_path) == []


@pytest.mark.feature("test-clock-read-at-load-refused")
def test_a_scan_of_tests_that_breaks_says_so_and_holds_the_job(tmp_path: Path) -> None:
    ran, summary = _own_rules(tmp_path, [], 0, changes=("tests/test_new.py",), tests_code=2)
    assert ran.returncode == 0
    assert "did not grade this head" in summary
    assert "changed tests scan exited 2" in ran.stderr
    assert "::error title=own-rules::" in ran.stderr
    assert _held(tmp_path)


def _finding(rule: str) -> dict[str, Any]:
    return {
        "check_id": f"home.runner._work._temp.grader..semgrep-incidents.{rule}",
        "path": "scripts/a.py",
        "start": {"line": 7},
        "extra": {"message": "Say why\n  in words."},
    }


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize("code", [0, 1])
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
def test_a_scan_that_breaks_says_so_and_holds_the_job(tmp_path: Path) -> None:
    ran, summary = _own_rules(tmp_path, None, 2)
    assert ran.returncode == 0
    assert "did not grade this head" in summary
    assert "Syntax error: node was unexpected" in ran.stderr
    assert "::error title=own-rules::" in ran.stderr
    assert _held(tmp_path)


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize("results,code", [(None, 0), ([], 2), ([_finding("sample")], 2)])
def test_an_unreadable_scan_holds_even_with_findings(
    tmp_path: Path, results: list[dict[str, Any]] | None, code: int
) -> None:
    ran, summary = _own_rules(
        tmp_path,
        results,
        code,
    )
    assert ran.returncode == 0
    assert _held(tmp_path)
    assert "did not grade this head" in summary
    assert "No new finding." not in summary
    assert "node was unexpected" in ran.stderr
    assert "::error title=own-rules::" in ran.stderr


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_a_slow_pattern_is_named_beside_our_own_rules_and_holds_the_job(tmp_path: Path) -> None:
    found = {"path": "scripts/gates/a.py", "line": 39, "rule": "sonar-slow-pattern", "text": "Too slow."}
    asked = [tmp_path / "base", tmp_path]
    reader = f"import json, sys\nassert sys.argv[1:] == ['--base', {str(asked[0])!r}, '--head', {str(asked[1])!r}]\n"
    ran, summary = _own_rules(tmp_path, [_finding("planted-rule")], 1, reader=f"{reader}print(json.dumps({found}))\n")
    assert ran.returncode == 0, ran.stderr
    named = "scripts/gates/a.py:39: sonar-slow-pattern: Too slow."
    assert f"::error file=scripts/gates/a.py,line=39,title=sonar-slow-pattern::{named}" in ran.stdout.splitlines()
    assert "title=planted-rule::" in ran.stdout
    assert f"- {named}\n" in summary
    assert _held(tmp_path)


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_a_reader_of_sonar_findings_that_breaks_says_so_and_holds_the_job(tmp_path: Path) -> None:
    ran, summary = _own_rules(tmp_path, [], 0, reader="raise SystemExit(1)\n")
    assert ran.returncode == 0
    assert "did not grade this head" in summary
    assert "Sonar reader exited 1" in ran.stderr
    assert "::error title=own-rules::" in ran.stderr
    assert _held(tmp_path)


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_each_line_rule_of_sonar_has_a_rule_of_ours_that_takes_its_mark() -> None:
    files = [
        ROOT / ".semgrep-incidents" / name for name in ("sonar-gate-findings.yml", "sonar-sort-without-compare.yml")
    ]
    rules = [rule for path in files for rule in yaml.safe_load(path.read_text())["rules"]]
    named = {word for rule in rules for word in rule["message"].split() if word.startswith("(S")}
    assert {word.strip("():.,") for word in named} == SONAR_RULES
    assert [rule["id"] for rule in rules if "NOSONAR" not in json.dumps(rule)] == []


@pytest.mark.feature("type-proof-names-static-findings")
def test_the_scan_reads_both_folders_of_our_own_rules_from_the_copy_of_dev() -> None:
    env = _step("branch-own-rules", OWN_RULES)["env"]
    assert env["CONFIGS"] == "${{ runner.temp }}/grader/.semgrep"
    script = (ROOT / ".github/scripts/semgrep-parallel.sh").read_text()
    assert 'args+=(--config "$RUNNER_TEMP/grader/.semgrep-incidents")' in script


@pytest.mark.feature("type-proof-names-static-findings")
def test_the_unreadable_scan_fresh_check_is_registered_and_passes() -> None:
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["own-rules-unreadable"]()


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize(
    "old,new",
    [
        ('echo "held=true" >> "$GITHUB_OUTPUT"', "true"),
        ("::error title=own-rules::", "::warning title=own-rules::"),
        ("run: exit 1", "run: exit 0"),
    ],
)
def test_the_unreadable_scan_fresh_check_rejects_lost_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> None:
    from scripts.swarm import fresh_proof

    target = tmp_path / ".github/workflows/proofs.yml"
    target.parent.mkdir(parents=True)
    target.write_text((ROOT / ".github/workflows/proofs.yml").read_text().replace(old, new))
    monkeypatch.setattr(fresh_proof, "SOURCE", tmp_path)
    assert not fresh_proof.CHECKS["own-rules-unreadable"]()
