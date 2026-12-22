import copy
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_lab_admission, ci_lab_jobs, ci_runner_trust, ci_tests_file, gate_protected

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / ci_tests_file.FOLDER
LAB = ci_tests_file.LAB_JOBS
CALLERS = {
    "access-audit.yml/audit": "audit",
    "actions-storage.yml/prune": "prune",
    "branch-lanes.yml/grade": "grade",
    "changelog.yml/changelog": "changelog",
    "equivalence.yml/ledger-equivalence": "ledger-equivalence",
    "proofs.yml/queue-evidence": "queue-evidence",
    "vm-release.yml/raise": "raise",
}
SECRETS = {
    "audit": {"TCC_CI_CLIENT_ID", "TCC_CI_APP_PRIVATE_KEY"},
    "prune": {"AGENTICORE_APP_ID", "AGENTICORE_APP_PRIVATE_KEY"},
    "changelog": {"TCC_CI_CLIENT_ID", "TCC_CI_APP_PRIVATE_KEY"},
    "raise": {"TCC_CI_CLIENT_ID", "TCC_CI_APP_PRIVATE_KEY"},
}
Edit = Callable[[dict[str, Any]], object]


def _raw() -> dict[str, Any]:
    return {path.name: yaml.safe_load(path.read_text()) or {} for path in sorted(FOLDER.glob("*.y*ml"))}


def _policy() -> dict[str, Any]:
    return json.loads((ROOT / ci_runner_trust.ACTORS).read_text())


def test_every_job_of_the_called_file_has_its_one_caller_and_gets_only_the_secrets_it_names() -> None:
    workflows = _raw()
    calls = {
        f"{file}/{name}": job
        for file, workflow in workflows.items()
        for name, job in (workflow.get("jobs") or {}).items()
        if job.get("uses") == ci_lab_jobs.CALL
    }
    assert {key: job["with"]["job"] for key, job in calls.items()} == CALLERS
    jobs = workflows[LAB]["jobs"]
    assert set(jobs) - {ci_tests_file.ADMISSION} == set(CALLERS.values())
    named = {name: set(re.findall(r"secrets\.(\w+)", json.dumps(job))) for name, job in jobs.items()}
    assert {name: held for name, held in named.items() if held} == SECRETS
    assert {key for key, job in calls.items() if "secrets" in job} == {
        key for key, name in CALLERS.items() if name in SECRETS
    }
    assert ci_tests_file.problems(workflows) == []


def test_a_call_reads_back_as_the_job_it_names_with_the_callers_own_conditions() -> None:
    workflows, policy = _raw(), _policy()
    seen = ci_tests_file.view(workflows, policy)
    assert LAB not in seen
    for key, name in CALLERS.items():
        file, _, caller = key.partition("/")
        call, target, job = workflows[file]["jobs"][caller], workflows[LAB]["jobs"][name], seen[file]["jobs"][caller]
        assert job["steps"] == target["steps"]
        assert {part: job.get(part) for part in ("needs", "if", "permissions")} == {
            part: call.get(part) for part in ("needs", "if", "permissions")
        }
        assert not {"uses", "with", "secrets"} & set(job)
        pool = "anton-oss" if name == "ledger-equivalence" else "anton-oss-light"
        assert job["runs-on"] == ci_runner_trust.selector(policy, pool, trusted_reruns=True)
    assert ci_runner_trust.check(seen, policy) == []


def _call(workflows: dict[str, Any], key: str = "branch-lanes.yml/grade") -> dict[str, Any]:
    file, _, name = key.partition("/")
    return workflows[file]["jobs"][name]


def _set(target: Callable[[dict[str, Any]], dict[Any, Any]], **values: object) -> Edit:
    return lambda workflows: target(workflows).update({key.replace("_", "-"): value for key, value in values.items()})


def _lab_job(workflows: dict[str, Any]) -> dict[str, Any]:
    return workflows[LAB]["jobs"]["grade"]


ELSEWHERE = f"branch-lanes.yml/grade: the home lab jobs are called only at {ci_lab_jobs.CALL}"
NAMES = f"branch-lanes.yml/grade: the call names one job of {LAB} and at most its tag or release"
PASSES = "branch-lanes.yml/grade: the call passes secrets exactly when the job it names reads one"
WIRED = f"{LAB}/grade: a called job waits for the admission, runs by its name and is admitted"
OWN_KEYS = f"{LAB}: the file sets nothing a called job would hold beside its own keys"


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (_set(_call, uses=ci_lab_jobs.CALL.replace("@dev", "@main")), ELSEWHERE),
        (_set(_call, uses=f"./.github/workflows/{LAB}"), ELSEWHERE),
        (_set(_call, uses=ci_lab_jobs.CALL.replace("the-cloud-clockwork", "Outsider-1")), ELSEWHERE),
        (_set(_call, **{"with": {"job": "other"}}), NAMES),
        (_set(_call, **{"with": {"job": "grade", "runner": "anton-oss"}}), NAMES),
        (_set(_call, **{"with": None}), NAMES),
        (_set(_call, secrets="inherit"), PASSES),
        (_set(_lab_job, needs=["lab-admission", "audit"]), WIRED),
        (_set(_lab_job, **{"if": "always()"}), WIRED),
        (_set(_lab_job, runs_on="anton-oss-light"), WIRED),
        (_set(_lab_job, permissions={"contents": "write"}), WIRED),
        (_set(lambda workflows: workflows[LAB], env={"BASH_ENV": "hook.sh"}), OWN_KEYS),
        (_set(lambda workflows: workflows[LAB], permissions={"contents": "read"}), OWN_KEYS),
        (
            lambda workflows: workflows[LAB][True].update(push=None),
            f"{LAB}: the file runs only when it is called",
        ),
        (lambda workflows: workflows.pop(LAB), NAMES),
    ],
)
def test_a_call_or_a_called_job_wired_otherwise_is_refused(edit: Edit, problem: str) -> None:
    workflows = _raw()
    edit(workflows)
    assert problem in ci_tests_file.problems(workflows)


def test_a_call_that_drops_the_secrets_its_job_reads_is_refused() -> None:
    workflows = _raw()
    del workflows["vm-release.yml"]["jobs"]["raise"]["secrets"]
    assert ci_lab_jobs.problems(workflows) == [
        "vm-release.yml/raise: the call passes secrets exactly when the job it names reads one"
    ]


def test_a_tree_without_the_called_file_reads_as_it_is() -> None:
    workflows = {"ci.yml": {"jobs": {"unit": {"runs-on": "ubuntu-latest"}}}}
    assert ci_lab_jobs.inline(workflows, _policy()) == workflows
    assert ci_lab_jobs.problems(workflows) == []


def test_a_called_job_without_an_admitted_runner_never_reads_as_a_direct_one() -> None:
    workflows = _raw()
    workflows[LAB]["jobs"]["grade"]["runs-on"] = "anton-oss-light"
    with pytest.raises(ValueError, match="takes its runner from the admission$"):
        ci_lab_jobs.inline(workflows, _policy())


def _graded(edit: Edit) -> list[str]:
    tip, head = _raw(), _raw()
    edit(head)
    policy = _policy()
    before, after = ci_tests_file.view(tip, policy), ci_tests_file.view(head, policy)
    return gate_protected._preflight_problems(before, after) + gate_protected._equivalence_problems(before, after)


REFUSED_PREFLIGHT = "The head changes or removes the trusted branch lane preflight."
REFUSED_EQUIVALENCE = "The head changes the ledger equivalence grading; the protected branch grades with its own."


def test_the_protected_gate_accepts_the_called_form_against_the_same_direct_jobs_both_ways() -> None:
    called, policy = _raw(), _policy()
    direct = ci_tests_file.view(copy.deepcopy(called), policy)
    seen = ci_tests_file.view(called, policy)
    for tip, head in ((direct, seen), (seen, direct)):
        assert gate_protected._preflight_problems(tip, head) == []
        assert gate_protected._equivalence_problems(tip, head) == []


@pytest.mark.parametrize(
    ("job", "problem"), [("grade", REFUSED_PREFLIGHT), ("ledger-equivalence", REFUSED_EQUIVALENCE)]
)
def test_the_protected_gate_refuses_a_head_that_edits_the_called_steps(job: str, problem: str) -> None:
    def edit(workflows: dict[str, Any]) -> None:
        workflows[LAB]["jobs"][job]["steps"].insert(1, {"run": "true"})

    assert _graded(edit) == [problem]


def test_the_protected_gate_is_red_when_the_protected_branch_holds_no_equivalence_grading() -> None:
    def strip(workflows: dict[str, Any]) -> dict[str, Any]:
        workflows["equivalence.yml"]["jobs"]["ledger-equivalence"]["steps"] = [{"run": "true"}]
        return workflows

    policy = _policy()
    tip = strip(ci_tests_file.view(_raw(), policy))
    for head in (tip, ci_tests_file.view(_raw(), policy), {}):
        assert gate_protected._equivalence_problems(tip, head) == [
            "The protected branch holds no ledger equivalence grading to hold a head to."
        ]
    assert gate_protected._equivalence_problems({}, tip) == []


@pytest.mark.parametrize("file", [LAB, ci_tests_file.JOBS])
def test_only_the_tests_files_must_match_the_graded_commit(
    file: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compared: list[tuple[str, str]] = []

    def differing(graded: str, loaded: str) -> list[str]:
        compared.append((graded, loaded))
        return [ci_tests_file.JOBS]

    event, output = tmp_path / "event.json", tmp_path / "output"
    event.write_text("{}")
    values = {
        "GITHUB_REPOSITORY": ci_tests_file.REPOSITORY,
        "GITHUB_SHA": "a" * 40,
        "LOADED": "b" * 40,
        "JOB_WORKFLOW_REF": f"{ci_tests_file.REPOSITORY}/{ci_tests_file.FOLDER}/{file}@refs/heads/dev",
        "GITHUB_EVENT_NAME": "release",
        "GITHUB_REF": "refs/tags/v2.17.1544",
        "GITHUB_ACTOR": "tcc-main-ci[bot]",
        "GITHUB_TRIGGERING_ACTOR": "tcc-main-ci[bot]",
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_OUTPUT": str(output),
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(ci_tests_file, "differing", differing)
    monkeypatch.chdir(ROOT)
    assert ci_lab_admission.main() == (0 if file == LAB else 1)
    assert compared == ([] if file == LAB else [("a" * 40, "b" * 40)])
    if file == LAB:
        assert output.read_text() == "light=anton-oss-light\nstandard=anton-oss\nbatch=anton-oss-batch\n"
