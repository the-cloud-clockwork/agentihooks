"""The gate run grades the commit its head input names: every checkout it reaches reads that commit, and its admission
refuses a head that is not a commit of dev or whose workflow files dev has changed since."""

import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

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
    ("test.yml", "queue-fail-fast"),
    ("test.yml", "test-summary"),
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


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
def test_the_promotion_code_comes_from_the_run_and_not_from_the_head_it_checks() -> None:
    steps = _workflow("promote.yml")["jobs"]["promote"]["steps"]
    assert steps[0]["with"]["ref"] == "${{ github.sha }}"


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
def test_the_run_title_names_the_graded_commit_only_when_it_is_not_the_runs_own() -> None:
    named = "inputs.head && inputs.head != github.sha && format('Tests of {0} since {1}', inputs.head, inputs.base)"
    assert named in _workflow("test.yml")["run-name"]


@pytest.mark.feature("gate-grades-the-commit-whose-short-set-passed")
@pytest.mark.parametrize(
    ("head", "order", "files", "ref", "said"),
    [
        (HEAD, "ahead", "same", "refs/heads/dev", ""),
        (TIP, "identical", "same", "refs/heads/dev", ""),
        ("", "", "", "refs/heads/dev", ""),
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
