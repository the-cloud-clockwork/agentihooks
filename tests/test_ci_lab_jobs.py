import copy
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_branch_lanes, ci_lab_admission, ci_lab_jobs, ci_runner_trust, ci_tests_file, gate_protected

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / ci_tests_file.FOLDER
LAB = ci_tests_file.LAB_JOBS
CALL = ci_tests_file.LAB_CALL
ADMISSION = ci_tests_file.ADMISSION
CALLERS = {key: call["with"] for key, call in ci_lab_jobs.CALLS.items()}
FIRST_CALLS: list[dict[str, str]] = [
    {"job": "audit"},
    {"job": "prune"},
    {"job": "grade"},
    {"job": "changelog", "tag": ""},
    {"job": "ledger-equivalence"},
    {"job": "queue-evidence"},
    {"job": "raise", "release": ""},
]
KEPT = ("needs", "if", "permissions")
Workflows = dict[str, Any]
Edit = Callable[[Workflows], object]


def _policy() -> dict[str, Any]:
    return json.loads((ROOT / ci_runner_trust.ACTORS).read_text())


def _optional() -> dict[str, Any]:
    return {"type": "string", "required": False, "default": ""}


def _split() -> Workflows:
    """Return the tree's workflows with every home lab job outside Tests moved into the called file."""
    found = {path.name: yaml.safe_load(path.read_text()) or {} for path in sorted(FOLDER.glob("*.y*ml"))}
    inputs = {"job": {"type": "string", "required": True}, "tag": _optional(), "release": _optional()}
    fresh = {"name": "Lab jobs", "on": {"workflow_call": {"inputs": inputs}}, "jobs": {}}
    jobs = found.setdefault(LAB, fresh)["jobs"]
    jobs[ADMISSION] = copy.deepcopy(ci_tests_file.ADMISSION_JOB)
    for (file, name), given in CALLERS.items():
        job, target = found[file]["jobs"][name], given["job"]
        if job.get("uses") != CALL:
            pool = "standard" if target == "ledger-equivalence" else "light"
            jobs[target] = {key: value for key, value in job.items() if key not in KEPT} | {
                "needs": ADMISSION,
                "if": f"inputs.job == '{target}'",
                "runs-on": f"${{{{ needs.{ADMISSION}.outputs.{pool} }}}}",
            }
            kept = {key: job[key] for key in KEPT if key in job}
            handed = {"secrets": "inherit"} if target in ci_lab_jobs.READS else {}
            found[file]["jobs"][name] = kept | {"uses": CALL, "with": given} | handed
    jobs[ci_lab_jobs.UNKNOWN] = ci_lab_jobs.unknown([given["job"] for given in CALLERS.values()])
    return found


def test_the_reviewed_callers_name_every_job_and_only_app_key_jobs_inherit() -> None:
    workflows = _split()
    calls = {
        (file, name): job
        for file, workflow in workflows.items()
        for name, job in (workflow.get("jobs") or {}).items()
        if job.get("uses") == CALL
    }
    assert calls == ci_lab_jobs.CALLS
    assert set(workflows[LAB]["jobs"]) == {given["job"] for given in CALLERS.values()} | {ADMISSION, "unknown"}
    inheriting = {key for key, job in calls.items() if job.get("secrets") == "inherit"}
    assert {calls[key]["with"]["job"] for key in inheriting} == set(ci_lab_jobs.READS)
    assert inheriting == {key for key, uses in ci_tests_file.INHERITS.items() if uses == CALL}
    assert ci_tests_file.problems(workflows) == []


def test_a_call_reads_back_as_the_job_it_names_with_the_callers_own_conditions() -> None:
    workflows, policy = _split(), _policy()
    seen = ci_tests_file.view(workflows, policy)
    assert LAB not in seen
    for (file, name), given in CALLERS.items():
        call, target, job = (
            workflows[file]["jobs"][name],
            workflows[LAB]["jobs"][given["job"]],
            seen[file]["jobs"][name],
        )
        assert job["steps"] == target["steps"]
        assert {key: job.get(key) for key in KEPT} == {key: call.get(key) for key in KEPT}
        assert not {"uses", "with", "secrets"} & set(job)
        pool = "anton-oss" if given["job"] == "ledger-equivalence" else "anton-oss-light"
        assert job["runs-on"] == ci_runner_trust.selector(policy, pool, trusted_reruns=True)
    assert ci_runner_trust.check(seen, policy) == []
    assert seen["lab-check.yml"] == workflows["lab-check.yml"]


def _call(workflows: Workflows) -> dict[Any, Any]:
    return workflows["branch-lanes.yml"]["jobs"]["grade"]


def _raise(workflows: Workflows) -> dict[Any, Any]:
    return workflows["vm-release.yml"]["jobs"]["raise"]


def _lab(workflows: Workflows) -> dict[Any, Any]:
    return workflows[LAB]


def _job(name: str) -> Callable[[Workflows], dict[Any, Any]]:
    return lambda workflows: workflows[LAB]["jobs"][name]


def _events(workflows: Workflows) -> dict[Any, Any]:
    lab = workflows[LAB]
    return lab["on"] if "on" in lab else lab[True]


def _inputs(workflows: Workflows) -> dict[Any, Any]:
    return _events(workflows)["workflow_call"]["inputs"]


def _set(target: Callable[[Workflows], dict[Any, Any]], values: dict[Any, Any]) -> Edit:
    return lambda workflows: target(workflows).update(values)


GRADE = "branch-lanes.yml/grade"
DIFFERS = f"the call of {LAB} differs from the one reviewed for this job"
LACKS = f"{GRADE}: {LAB} lacks the job or an input this call names"
WIRED = f"{LAB}/grade: a called job waits for the admission, runs by its name and is admitted"
READS = f"{LAB}/grade: a called job reads only the secrets reviewed for it"
OWN_KEYS = f"{LAB}: the file sets nothing a called job would hold beside its own keys"
CALLED = f"{LAB}: the file runs only when it is called, and a call must give the job alone"
FAILS = f"{LAB}/unknown: the job that fails an unknown name differs from the reviewed one"


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (_set(_call, {"uses": CALL.replace("@dev", "@main")}), f"{GRADE}: {DIFFERS}"),
        (_set(_call, {"uses": f"./.github/workflows/{LAB}"}), f"{GRADE}: {DIFFERS}"),
        (_set(_call, {"with": {"job": "audit"}}), f"{GRADE}: {DIFFERS}"),
        (_set(_call, {"with": {"job": "grade", "tag": "v1"}}), f"{GRADE}: {DIFFERS}"),
        (_set(_call, {"if": "false"}), f"{GRADE}: {DIFFERS}"),
        (_set(_call, {"permissions": "write-all"}), f"{GRADE}: {DIFFERS}"),
        (_set(_call, {"continue-on-error": True}), f"{GRADE}: {DIFFERS}"),
        (_set(_call, {"secrets": "inherit"}), f"{GRADE}: {DIFFERS}"),
        (lambda workflows: _raise(workflows).pop("secrets"), f"vm-release.yml/raise: {DIFFERS}"),
        (
            lambda workflows: workflows["lab-check.yml"]["jobs"].update(copy=copy.deepcopy(_call(workflows))),
            f"lab-check.yml/copy: {DIFFERS}",
        ),
        (lambda workflows: _lab(workflows)["jobs"].pop("grade"), LACKS),
        (
            lambda workflows: _inputs(workflows).pop("release"),
            LACKS.replace(GRADE, "vm-release.yml/raise"),
        ),
        (_set(_job("grade"), {"uses": "./.github/workflows/semgrep.yml"}), WIRED),
        (_set(_job("grade"), {"needs": [ADMISSION, "audit"]}), WIRED),
        (_set(_job("grade"), {"if": "always()"}), WIRED),
        (_set(_job("grade"), {"runs-on": "anton-oss-light"}), WIRED),
        (_set(_job("grade"), {"permissions": {"contents": "write"}}), WIRED),
        (_set(_job("grade"), {"environment": "pypi"}), WIRED),
        (_set(_job("grade"), {"env": {"HELD": "${{ secrets.TCC_CI_CLIENT_ID }}"}}), READS),
        (_set(_job("grade"), {"env": {"HELD": "${{ toJSON(secrets) }}"}}), READS),
        (_set(_job("grade"), {"env": {"HELD": "${{ toJSON(SECRETS) }}"}}), READS),
        (_set(_job("grade"), {"env": {"HELD": "${{ Secrets['SONAR_TOKEN'] }}"}}), READS),
        (
            _set(_job("raise"), {"env": {"HELD": "${{ SECRETS.SONAR_TOKEN }}"}}),
            f"{LAB}/raise: a called job reads only the secrets reviewed for it",
        ),
        (
            _set(_job("raise"), {"env": {"HELD": "${{ secrets.SONAR_TOKEN }}"}}),
            f"{LAB}/raise: a called job reads only the secrets reviewed for it",
        ),
        (_set(_lab, {"env": {"BASH_ENV": "hook.sh"}}), OWN_KEYS),
        (_set(_lab, {"permissions": {"contents": "read"}}), OWN_KEYS),
        (_set(_events, {"push": None}), CALLED),
        (_set(_inputs, {"pool": {"type": "string", "required": True}}), CALLED),
        (lambda workflows: _inputs(workflows).pop("job"), CALLED),
        (lambda workflows: _lab(workflows)["jobs"].pop("unknown"), FAILS),
        (_set(_job("unknown"), {"if": "false"}), FAILS),
        (lambda workflows: _lab(workflows)["jobs"].update(extra=copy.deepcopy(_job("grade")(workflows))), FAILS),
        (lambda workflows: workflows.pop(LAB), LACKS),
    ],
)
def test_a_call_or_a_called_file_wired_otherwise_is_refused(edit: Edit, problem: str) -> None:
    workflows = _split()
    edit(workflows)
    assert problem in ci_lab_jobs.problems(workflows)
    assert problem in ci_tests_file.problems(workflows)


def test_an_unknown_name_fails_the_call_and_names_itself() -> None:
    job = ci_lab_jobs.unknown(["raise", "audit"])
    assert job["if"] == """${{ !contains(fromJSON('["audit","raise"]'), inputs.job) }}"""
    assert (job["runs-on"], job["timeout-minutes"]) == ("ubuntu-latest", 1)
    [step] = job["steps"]
    assert step["env"] == {"JOB": "${{ inputs.job }}"}
    done = subprocess.run(["bash", "-e", "-c", step["run"]], env={"JOB": "gone"}, capture_output=True, text=True)
    assert (done.returncode, done.stdout) == (1, f"::error::{LAB} holds no job named gone\n")


def test_the_called_file_keeps_every_job_and_input_the_first_callers_on_main_name() -> None:
    lab = _split()[LAB]
    inputs = _inputs({LAB: lab})
    for given in FIRST_CALLS:
        assert given["job"] in lab["jobs"]
        assert set(given) <= set(inputs)
    assert [name for name, spec in inputs.items() if spec["required"]] == ["job"]
    assert {spec.get("default") for name, spec in inputs.items() if name != "job"} == {""}


def test_a_tree_without_the_called_file_reads_as_it_is() -> None:
    workflows = {"ci.yml": {"jobs": {"unit": {"runs-on": "ubuntu-latest"}}}, "empty.yml": {}}
    assert ci_lab_jobs.inline(workflows, _policy()) == workflows
    assert ci_lab_jobs.problems(workflows) == []


def test_a_called_job_without_an_admitted_runner_never_reads_as_a_direct_one() -> None:
    workflows = _split()
    _job("grade")(workflows)["runs-on"] = "anton-oss-light"
    with pytest.raises(ValueError, match=f"^{LAB}: a called job takes its runner from the admission$"):
        ci_lab_jobs.inline(workflows, _policy())


def test_the_branch_grader_takes_an_admitted_runner_only_beside_the_reviewed_admission_job() -> None:
    lab = _split()[LAB]
    assert ci_branch_lanes.runner_problems(lab) == []
    asks = "job grade asks for private runner label "
    foreign = copy.deepcopy(lab)
    foreign["jobs"]["grade"]["runs-on"] = "anton-heavy"
    assert ci_branch_lanes.runner_problems(foreign) == [f"{asks}anton-heavy"]
    lab["jobs"][ADMISSION]["steps"].insert(0, {"run": "true"})
    assert f"{asks}${{{{ needs.lab-admission.outputs.light }}}}" in ci_branch_lanes.runner_problems(lab)


REFUSED_PREFLIGHT = "The head changes or removes the trusted branch lane preflight."
REFUSED_EQUIVALENCE = "The head changes the ledger equivalence grading; the protected branch grades with its own."


def _protected(tip: Workflows, head: Workflows) -> list[str]:
    return gate_protected._preflight_problems(tip, head) + gate_protected._equivalence_problems(tip, head)


def test_the_protected_gate_takes_a_call_for_the_direct_job_it_replaces_both_ways() -> None:
    policy = _policy()
    called = ci_tests_file.view(_split(), policy)
    direct = {path.name: yaml.safe_load(path.read_text()) or {} for path in sorted(FOLDER.glob("*.y*ml"))}
    direct = ci_tests_file.view(direct, policy)
    assert _protected(direct, called) == _protected(called, direct) == []


@pytest.mark.parametrize(
    ("job", "problem"), [("grade", REFUSED_PREFLIGHT), ("ledger-equivalence", REFUSED_EQUIVALENCE)]
)
def test_the_protected_gate_refuses_a_head_that_edits_the_called_steps(job: str, problem: str) -> None:
    head, policy = _split(), _policy()
    _job(job)(head)["steps"].insert(1, {"run": "true"})
    assert _protected(ci_tests_file.view(_split(), policy), ci_tests_file.view(head, policy)) == [problem]


def test_the_protected_gate_is_red_when_the_protected_branch_holds_no_equivalence_grading() -> None:
    graded = {"equivalence.yml": ci_tests_file.view(_split(), _policy())["equivalence.yml"]}
    tip = copy.deepcopy(graded)
    tip["equivalence.yml"]["jobs"]["ledger-equivalence"]["steps"] = [{"run": "true"}]
    missing = ["The protected branch holds no ledger equivalence grading to hold a head to."]
    assert gate_protected._equivalence_problems(tip, tip) == missing
    assert gate_protected._equivalence_problems(tip, {}) == missing
    assert gate_protected._equivalence_problems(tip, graded) == missing
    assert gate_protected._equivalence_problems({}, tip) == []


@pytest.mark.parametrize("ref", ["refs/heads/dev", "refs/heads/main", "refs/pull/7/merge"])
def test_a_release_run_is_admitted_through_devs_copy_alone_and_never_compared(
    ref: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def differing(graded: str, loaded: str) -> list[str]:
        raise AssertionError(f"compared {graded} with {loaded}")

    event, output = tmp_path / "event.json", tmp_path / "output"
    event.write_text("{}")
    values = {
        "GITHUB_REPOSITORY": ci_tests_file.REPOSITORY,
        "GITHUB_SHA": "a" * 40,
        "LOADED": "b" * 40,
        "JOB_WORKFLOW_REF": f"{ci_tests_file.REPOSITORY}/{ci_tests_file.FOLDER}/{LAB}@{ref}",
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
    assert ci_lab_admission.main() == 0
    labels = ("anton-oss-light", "anton-oss", "anton-oss-batch") if ref == "refs/heads/dev" else ("ubuntu-latest",) * 3
    assert output.read_text() == "light={}\nstandard={}\nbatch={}\n".format(*labels)
