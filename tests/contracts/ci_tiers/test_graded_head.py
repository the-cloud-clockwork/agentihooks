"""The gate run grades the commit its head input names: every checkout it reaches reads that commit, and its admission
refuses a head that is not a commit of dev or whose workflow files dev has changed since."""

import json
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from tests import mutation_run, test_ci_sonar_speed
from tests.contracts.ci_tiers.test_workflow import enabled
from tests.test_ci_hosted_lanes import _evaluate

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"
HEAD, TIP, BASE = "a" * 40, "b" * 40, "c" * 40
ELSEWHERE = {
    ("promote.yml", "promote"),
    ("test.yml", "queue-order"),
    ("test.yml", "reuse"),
    ("test.yml", "select"),
    ("test.yml", "lab-authority"),
    ("test.yml", "lab-verdict"),
    ("test.yml", "gate-required"),
    ("test.yml", "queue-fail-fast"),
    ("test.yml", "test-summary"),
    ("test.yml", "mutation-start"),
}


def _workflow(file: str) -> dict[str, Any]:
    return yaml.safe_load((WORKFLOWS / file).read_text())


def _checkouts(file: str) -> Iterator[tuple[str, str, str]]:
    for name, job in _workflow(file)["jobs"].items():
        if str(job.get("if", "")).startswith("github.event_name == 'pull_request' &&"):
            continue
        if str(job.get("uses", "")).startswith("./"):
            yield from _checkouts(job["uses"].rsplit("/", 1)[1])
        for step in job.get("steps", []):
            inputs = step.get("with", {})
            if str(step.get("uses", "")).startswith("actions/checkout@") and "repository" not in inputs:
                yield file, name, str(inputs.get("ref", ""))


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
def test_every_checkout_the_gate_reaches_reads_the_graded_commit() -> None:
    found = list(_checkouts("test.yml"))
    strays = {
        (file, job)
        for file, job, ref in found
        if "github.event.inputs.head" not in ref and ref != "${{ steps.base.outputs.sha }}"
    }
    assert strays == ELSEWHERE
    assert len({file for file, _, _ in found}) >= 10


@pytest.mark.feature("one-mutation-run")
def test_every_checkout_of_the_mutation_run_reads_the_commit_it_names() -> None:
    refs = [
        str(step["with"].get("ref", ""))
        for job in mutation_run.jobs().values()
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/checkout@") and "repository" not in step["with"]
    ]
    assert len(refs) >= len(mutation_run.JOBS)
    assert [ref for ref in refs if "github.event.inputs.head" not in ref] == []


CI = "tcc-main-ci[bot]"


class _Unset:
    def __getattr__(self, name: str) -> str:
        return ""


def _ran(admitted: bool, attempt: int = 2) -> set[str]:
    """The jobs of a gate run that start when admission ends this way; one without a status function needs every need."""
    jobs = _workflow("test.yml")["jobs"]
    ended: dict[str, SimpleNamespace] = {}
    while len(ended) < len(jobs):
        before = len(ended)
        for name, job in jobs.items():
            needs = [job["needs"]] if isinstance(job.get("needs"), str) else job.get("needs", [])
            if name in ended or not set(needs) <= ended.keys():
                continue
            held = {need: ended[need] for need in needs}
            condition = job.get("if", True)
            free = re.search(r"\b(always|cancelled|failure)\(\)", str(condition))
            runs = (free or all(need.result == "success" for need in held.values())) and enabled(
                condition, "workflow_dispatch", held, attempt=attempt
            )
            result = "failure" if name == "admission" and not admitted else "success" if runs else "skipped"
            ended[name] = SimpleNamespace(result=result, outputs=_Unset())
        assert len(ended) > before, jobs.keys() - ended.keys()
    return {name for name, job in ended.items() if job.result == "success"}


def _reads_head(job: dict[str, Any]) -> bool:
    called = str(job.get("uses", ""))
    text = (WORKFLOWS / called.rsplit("/", 1)[1]).read_text() if called.startswith("./") else json.dumps(job)
    return "github.event.inputs.head" in text


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
def test_no_job_reads_the_sent_commit_after_admission_refused_it() -> None:
    readers = {name for name, job in _workflow("test.yml")["jobs"].items() if _reads_head(job)}
    assert {"feature-suite", "tick-scale", "tick-pattern-tree", "hierarchy-cpu"} <= readers
    assert _ran(admitted=False) & readers == set()
    assert {"feature-suite", "tick-scale", "tick-pattern-tree", "mutation-start"} <= _ran(admitted=True)


@pytest.mark.feature("gate-reserved-at-the-push")
def test_the_first_attempt_of_a_gate_runs_no_job_and_the_next_one_runs_them() -> None:
    assert _ran(admitted=True, attempt=1) == set()
    assert {"admission", "reuse", "lab-authority", "lab-verdict", "gate-required", "test-summary"} <= _ran(True)


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
def test_the_promotion_code_comes_from_the_run_and_not_from_the_head_it_checks() -> None:
    steps = _workflow("promote.yml")["jobs"]["promote"]["steps"]
    assert steps[0]["with"]["ref"] == "${{ github.sha }}"


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
def test_the_run_title_names_the_graded_commit_only_when_it_is_not_the_runs_own() -> None:
    named = "inputs.head && inputs.head != github.sha && format('Tests of {0} since {1}', inputs.head, inputs.base)"
    assert named in _workflow("test.yml")["run-name"]


@pytest.mark.feature("gate-reserved-at-the-push")
@pytest.mark.parametrize(
    ("ref", "actor", "told"),
    [
        ("refs/heads/dev", "nestorcolt", True),
        ("refs/heads/dev", "agenticore-app[bot]", True),
        ("refs/heads/dev", CI, False),
        ("refs/heads/task", "nestorcolt", False),
    ],
)
def test_the_title_of_a_gate_started_by_hand_says_why_it_runs_nothing_and_names_the_way(
    ref: str, actor: str, told: bool
) -> None:
    run = {"event_name": "workflow_dispatch", "ref": ref, "actor": actor, "sha": TIP}
    title = _evaluate(_workflow("test.yml")["run-name"], {"head": HEAD, "base": BASE}, **run)
    refused = "Skipped, since only CI starts a gate on dev. Rerun Start the gate in the Dev push run of the commit"
    assert title == (refused if told else f"Tests of {HEAD} since {BASE}")


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
@pytest.mark.parametrize(
    ("head", "order", "files", "ref", "said"),
    [
        (HEAD, "ahead", "same", "refs/heads/dev", ""),
        (TIP, "identical", "same", "refs/heads/dev", ""),
        ("", "", "", "refs/heads/dev", "name the proven commit"),
        ("", "", "", "refs/heads/task", ""),
        (HEAD, "diverged", "same", "refs/heads/dev", "outside the history of dev"),
        (HEAD, "behind", "same", "refs/heads/dev", "outside the history of dev"),
        (HEAD, "ahead", "older", "refs/heads/dev", "workflow files of dev changed"),
        ("dev", "ahead", "same", "refs/heads/dev", "it is a full commit"),
        (HEAD, "ahead", "same", "refs/heads/task", "Only a run on dev"),
        (BASE, "ahead", "same", "refs/heads/dev", "last promoted dev revision"),
    ],
)
def test_the_admission_takes_only_a_dev_commit_with_the_runs_workflow_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, head: str, order: str, files: str, ref: str, said: str
) -> None:
    [mint, admit] = _workflow("test.yml")["jobs"]["admission"]["steps"]
    assert (mint["id"], mint["if"]) == ("app-token", "inputs.head != ''")
    assert mint["uses"].startswith("actions/create-github-app-token@")
    assert {name: value for name, value in mint["with"].items() if name.startswith("permission-")} == {
        "permission-contents": "read"
    }
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        f'case "$2" in */compare/{head}...{TIP}) echo "{order}";; */git/trees/{TIP}) echo same;; '
        f'*/git/trees/{head}) echo "{files}";; *) exit 9;; esac\n'
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    for name, value in {
        "GITHUB_ACTOR": "tcc-main-ci[bot]",
        "GITHUB_TRIGGERING_ACTOR": "tcc-main-ci[bot]",
        "GITHUB_REF": ref,
        "GITHUB_SHA": TIP,
        "GITHUB_REPOSITORY": "o/r",
        "GATE_PLANT": "true",
        "GATE_BASE": BASE,
        "GATE_HEAD": head,
    }.items():
        monkeypatch.setenv(name, value)
    bash = shutil.which("bash")
    assert bash
    ran = subprocess.run([bash, "-e", "-c", admit["run"]], capture_output=True, text=True)
    assert (ran.returncode == 0) == (said == ""), ran.stdout + ran.stderr
    assert said in ran.stdout


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize(
    ("actor", "again"),
    [
        *((hand, by) for hand in ("agenticore-app[bot]", "nestorcolt", "tcc-main-ci", "") for by in (hand, CI)),
        (CI, "nestorcolt"),
        (CI, "agenticore-app[bot]"),
    ],
)
@pytest.mark.parametrize("head", [HEAD, ""])
@pytest.mark.parametrize("ref", ["refs/heads/dev", "refs/heads/task"])
def test_the_admission_ends_a_gate_that_ci_did_not_start_with_its_reason(
    actor: str, again: str, head: str, ref: str
) -> None:
    [_, admit] = _workflow("test.yml")["jobs"]["admission"]["steps"]
    logins = {"GITHUB_ACTOR": actor, "GITHUB_TRIGGERING_ACTOR": again}
    env = {**logins, "GITHUB_REF": ref, "GITHUB_SHA": TIP, "GITHUB_REPOSITORY": "o/r"}
    sent = {"GATE_PLANT": "true", "GATE_BASE": BASE, "GATE_HEAD": head}
    bash = shutil.which("bash")
    assert bash
    ran = subprocess.run([bash, "-e", "-c", admit["run"]], env=env | sent, capture_output=True, text=True)
    by_hand = "Only CI starts a gate on dev" in ran.stdout and "rerun the job Start the gate" in ran.stdout
    assert by_hand == (ref == "refs/heads/dev")
    assert ran.returncode == (0 if ref != "refs/heads/dev" and not head else 1), ran.stdout + ran.stderr


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
@pytest.mark.parametrize("graded", [HEAD, ""])
def test_sonar_names_the_graded_commit_as_the_one_it_scanned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, graded: str
) -> None:
    [scan] = [step for step in _workflow("test.yml")["jobs"]["sonar"]["steps"] if step.get("name") == "SonarQube Scan"]
    assert scan["env"]["GRADED"] == "${{ github.event.inputs.head }}"
    monkeypatch.setenv("GRADED", graded)
    ran, *_ = test_ci_sonar_speed._scan(tmp_path, cached=True)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    named = [word for word in (tmp_path / "scan").read_text().split() if word.startswith("-Dsonar.scm.revision=")]
    assert named == ([f"-Dsonar.scm.revision={graded}"] if graded else [])
