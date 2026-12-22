import copy
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_jobs, ci_runner_trust, ci_tests_file

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ci_tests_file.FOLDER
JOBS = f"{FOLDER}/{ci_tests_file.JOBS}"
GATE = ci_jobs.GATE
Job = dict[str, Any]
DEV = {"path": ci_tests_file.DEV_CALL, "ref": ci_jobs.TESTS_REF, "sha": "d" * 40}
OWN = {"path": f"{ci_tests_file.REPOSITORY}/{JOBS}@{'a' * 40}", "ref": "refs/pull/7/merge", "sha": "a" * 40}
Commit = Callable[[dict[str, str]], str]


@pytest.fixture
def commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Commit:
    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> str:
        identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
        return subprocess.run(["git", *identity, *args], check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("remote", "add", "origin", str(tmp_path))

    def make(files: dict[str, str]) -> str:
        for name, text in files.items():
            path = tmp_path / FOLDER / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        git("add", ".")
        git("commit", "-q", "--allow-empty", "-m", "c")
        return git("rev-parse", "HEAD")

    return make


FILES = {
    ci_tests_file.JOBS: "jobs:\n  a:\n    uses: ./.github/workflows/smoke.yml\n",
    "smoke.yml": "jobs:\n  b:\n    uses: ./.github/workflows/inner.yml\n",
    "inner.yml": "jobs: {}\n",
    "other.yml": "jobs: {}\n",
}


@pytest.mark.parametrize(
    ("file", "copy"),
    [(ci_tests_file.JOBS, "own"), ("smoke.yml", "own"), ("inner.yml", "own"), ("other.yml", "dev"), (None, "dev")],
)
def test_an_edit_of_any_called_file_runs_the_commits_own_copy(commit: Commit, file: str | None, copy: str) -> None:
    dev = commit(FILES)
    graded = commit({file: FILES[file] + "# edited\n"} if file else {})
    changed = [f"{FOLDER}/{file}"] if copy == "own" else []
    assert ci_tests_file.choose({"referenced_workflows": [{**DEV, "sha": dev}]}, graded) == (copy, changed)
    assert ci_tests_file.main(["same", "--graded", graded, "--loaded", dev]) == (copy == "own")


def test_a_file_only_one_commit_calls_counts_as_changed(commit: Commit) -> None:
    dev = commit(FILES)
    graded = commit({"inner.yml": "jobs:\n  c:\n    uses: ./.github/workflows/new.yml\n", "new.yml": "jobs: {}\n"})
    assert ci_tests_file.differing(graded, dev) == [f"{FOLDER}/inner.yml", f"{FOLDER}/new.yml"]


@pytest.mark.parametrize("record", [{}, {"referenced_workflows": [OWN]}])
def test_a_run_whose_record_names_no_dev_copy_runs_its_own(record: dict[str, Any]) -> None:
    assert ci_tests_file.choose(record, "a" * 40)[0] == "own"


def test_the_same_commit_never_differs_and_a_short_id_is_refused() -> None:
    assert ci_tests_file.differing("a" * 40, "a" * 40) == []
    with pytest.raises(ValueError, match="full commit ids"):
        ci_tests_file.differing("dev", "a" * 40)


def test_choose_writes_the_copy_for_the_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output, run = tmp_path / "output", tmp_path / "run.json"
    run.write_text(json.dumps({"referenced_workflows": [{**DEV, "sha": "a" * 40}]}))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert ci_tests_file.main(["choose", "--graded", "a" * 40, "--run", str(run)]) == 0
    assert output.read_text() == "copy=dev\n"


def _policy() -> dict[str, Any]:
    return json.loads((ROOT / FOLDER / "trusted-actors.json").read_text())


def _split() -> dict[str, dict[Any, Any]]:
    needs: Job = {"needs": [ci_tests_file.ADMISSION], "runs-on": "${{ needs.lab-admission.outputs.standard }}"}
    admission = {ci_tests_file.ADMISSION: dict(ci_tests_file.ADMISSION_CALL)}
    smoke = {"uses": f"./{FOLDER}/smoke.yml", "secrets": "inherit"}
    return {
        ci_tests_file.TRIGGER: {"name": "Tests", "on": "push", "jobs": ci_tests_file.trigger_jobs()},
        ci_tests_file.JOBS: {
            "name": "Tests jobs",
            "on": "workflow_call",
            "jobs": {**admission, "unit": {**needs, "steps": []}, "smoke": smoke},
        },
        "smoke.yml": {"on": "workflow_call", "jobs": {**admission, "run": {**needs, "steps": []}}},
        "lab-admission.yml": {"on": "workflow_call", "jobs": {"decide": {"runs-on": "ubuntu-latest"}}},
    }


def test_the_view_reads_the_two_files_as_one_workflow() -> None:
    runner = ci_runner_trust.selector(_policy(), "anton-oss", queue=True, trusted_reruns=True)
    job = {"runs-on": runner, "steps": []}
    split = _split()
    before = copy.deepcopy(split)
    assert ci_tests_file.view(split, _policy()) == {
        "test.yml": {"name": "Tests", "on": "push", "jobs": {"unit": job, "smoke": {"uses": f"./{FOLDER}/smoke.yml"}}},
        "smoke.yml": {"on": "workflow_call", "jobs": {"run": job}},
    }
    assert split == before
    assert ci_tests_file.problems(split) == []


def test_a_workflow_that_does_not_call_the_jobs_file_reads_as_it_is() -> None:
    plain = {"test.yml": {"on": "push", "jobs": {"unit": {"runs-on": "ubuntu-latest"}}}}
    assert ci_tests_file.view(plain, _policy()) == plain
    assert ci_tests_file.problems(plain) == []


def _input(split: dict[str, Any]) -> None:
    split["smoke.yml"]["jobs"]["run"]["runs-on"] = "${{ inputs.runner || needs.lab-admission.outputs.light }}"


def _unneeded(split: dict[str, Any]) -> None:
    split["smoke.yml"]["jobs"]["run"]["needs"] = []


def _foreign(split: dict[str, Any]) -> None:
    split["smoke.yml"]["jobs"]["lab-admission"] = {"uses": "outsider/repo/.github/workflows/lab-admission.yml@dev"}


def _gate(split: dict[str, Any]) -> None:
    split["test.yml"]["jobs"]["required"]["steps"] = [{"run": "true"}]


def _choice(split: dict[str, Any]) -> None:
    split["test.yml"]["jobs"]["tests"]["if"] = "true"


def _missing(split: dict[str, Any]) -> None:
    del split["tests-jobs.yml"]


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (_input, "smoke.yml/run: a job takes its runner from its own file's admission output alone"),
        (_unneeded, "smoke.yml/run: a job takes its runner from its own file's admission output alone"),
        (_foreign, "smoke.yml/lab-admission: the admission may only call lab-admission.yml"),
        (_gate, "test.yml: the jobs that choose the copy and require its gate differ from the reviewed ones"),
        (_choice, "test.yml: the jobs that choose the copy and require its gate differ from the reviewed ones"),
        (_missing, "test.yml: the workflow calls tests-jobs.yml, which is missing"),
    ],
)
def test_a_wiring_the_view_would_hide_is_refused(edit: Callable[[dict[str, Any]], None], problem: str) -> None:
    split = _split()
    edit(split)
    assert problem in ci_tests_file.problems(split)


@pytest.mark.parametrize(
    ("copy", "dev", "own", "green"),
    [
        ("dev", ("success", "success"), ("skipped", ""), True),
        ("own", ("skipped", ""), ("success", "success"), True),
        ("own", ("skipped", ""), ("failure", "success"), True),
        ("dev", ("failure", "failure"), ("skipped", ""), False),
        ("dev", ("cancelled", ""), ("skipped", ""), False),
        ("dev", ("skipped", ""), ("skipped", ""), False),
        ("own", ("success", "success"), ("skipped", ""), False),
        ("own", ("success", "success"), ("success", "success"), False),
        ("", ("skipped", ""), ("skipped", ""), False),
        ("", ("success", "success"), ("skipped", ""), False),
    ],
)
def test_the_required_check_passes_only_on_the_gate_of_the_chosen_copy(
    copy: str, dev: tuple[str, str], own: tuple[str, str], green: bool
) -> None:
    [step] = ci_tests_file.trigger_jobs()["required"]["steps"]
    env = {"COPY": copy, "DEV": dev[0], "DEV_GATE": dev[1], "OWN": own[0], "OWN_GATE": own[1]}
    assert set(step["env"]) == set(env)
    done = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert (done.returncode == 0) is green, done.stdout


def _row(name: str, conclusion: str | None = "success") -> Job:
    status = "completed" if conclusion else "in_progress"
    return {"name": name, "status": status, "conclusion": conclusion, "run_attempt": 1}


def _read(rows: list[Job], *called: dict[str, str]) -> list[tuple[str, str | None]]:
    found = ci_jobs.logical(rows, lambda: {"referenced_workflows": list(called)})
    return sorted((str(row["name"]), row["conclusion"]) for row in found)


CALLED = [
    _row("choose"),
    _row("tests", "skipped"),
    _row("tests / lab-admission / decide"),
    _row("tests / semgrep / lab-admission / decide"),
    _row("tests / unit (3.12, 1)"),
    _row(f"tests / {GATE}"),
]


@pytest.mark.parametrize("record", [DEV, OWN])
def test_a_run_of_the_called_file_reads_as_its_jobs(record: dict[str, str]) -> None:
    assert _read([*CALLED, _row(GATE)], record) == [(GATE, "success"), ("unit (3.12, 1)", "success")]


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", None])
def test_a_red_gate_of_test_yml_stands_and_an_unfinished_one_does_not_hide_the_called_gate(
    conclusion: str | None,
) -> None:
    found = dict(_read([*CALLED, _row(GATE, conclusion)], DEV))
    assert found[GATE] == (conclusion or "success")


def test_a_refused_admission_stays_listed() -> None:
    assert ("lab-admission / decide", "failure") in _read([_row("tests / lab-admission / decide", "failure")], DEV)


@pytest.mark.parametrize(
    "record",
    [
        {**DEV, "ref": "refs/tags/dev"},
        {**DEV, "path": DEV["path"].replace("the-cloud-clockwork", "outsider")},
        {**DEV, "path": DEV["path"].replace("@dev", "@main")},
        {**OWN, "path": OWN["path"].replace("tests-jobs", "other")},
    ],
)
def test_the_same_names_in_a_run_that_never_called_the_file_stay_as_they_are(record: dict[str, str]) -> None:
    assert _read(CALLED, record) == sorted((str(row["name"]), row["conclusion"]) for row in CALLED)


@pytest.mark.parametrize("extra", [_row("tests / unit (3.12, 1)", "failure"), _row("unit (3.12, 1)", "failure")])
def test_a_job_listed_twice_never_reads_as_one(extra: Job) -> None:
    rows = [*CALLED, extra]
    assert _read(rows, DEV) == sorted((str(row["name"]), row["conclusion"]) for row in rows)


def test_a_carried_job_inside_the_called_file_reads_under_its_own_name() -> None:
    executor = {"path": ci_jobs.EXECUTOR, "ref": ci_jobs.EXECUTOR_REF, "sha": "e" * 40}
    rows = [_row("tests / smoke / admission"), _row("tests / smoke / execute_job", "failure")]
    assert _read(rows, DEV, executor) == [("smoke", "failure")]


def test_the_promotion_scripts_read_the_called_file_alike() -> None:
    cases = [
        [*CALLED, _row(GATE)],
        [*CALLED, _row(GATE, "failure")],
        [*CALLED, _row("unit (3.12, 1)")],
        [*CALLED, _row("tests / unit (3.12, 1)")],
    ]
    script = (
        f"const {{ logicalJobs }} = require({json.dumps(str(ROOT / '.github/scripts/executor_jobs.cjs'))});"
        "const { cases, runs } = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        "Promise.all(runs.flatMap(run => cases.map(jobs => logicalJobs(jobs, async () => run))))"
        ".then(found => console.log(JSON.stringify(found)));"
    )
    runs = [{"referenced_workflows": [record]} for record in (DEV, OWN, {**DEV, "ref": "refs/tags/dev"})]
    body = json.dumps({"cases": cases, "runs": runs})
    done = subprocess.run(["node", "-e", script], input=body, capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == [ci_jobs.logical(rows, lambda run=run: run) for run in runs for rows in cases]


def test_the_admission_file_decides_for_itself_and_checks_what_the_run_loaded() -> None:
    workflow = yaml.safe_load((ROOT / FOLDER / "lab-admission.yml").read_text())
    called = workflow[True]["workflow_call"]
    assert set(called) == {"outputs"}
    job = workflow["jobs"]["decide"]
    assert job["runs-on"] == "ubuntu-latest"
    assert job["env"] == {"JOB_WORKFLOW_REF": "${{ job.workflow_ref }}", "LOADED": "${{ job.workflow_sha }}"}
    policy, check, *rest = job["steps"]
    assert policy["with"]["ref"] == "dev"
    assert 'same --graded "$GITHUB_SHA" --loaded "$LOADED"' in check["run"]
    pools = [step["env"]["POOL"] for step in rest if "--admit" in step.get("run", "")]
    assert pools == list(called["outputs"]) == ["light", "standard", "batch"]
    for name, pool in called["outputs"].items():
        assert pool["value"] == f"${{{{ jobs.decide.outputs.{name} }}}}"


@pytest.mark.parametrize("ref", ["refs/pull/7/merge", "refs/heads/feature", "refs/heads/main"])
def test_a_copy_of_the_admission_off_dev_never_admits(ref: str) -> None:
    source = ci_runner_trust.Source(
        event="push",
        payload={},
        repository=ci_tests_file.REPOSITORY,
        sha="a" * 40,
        ref="refs/heads/dev",
        actor="nestorcolt",
        triggering_actor="nestorcolt",
        workflow_ref=ci_runner_trust.LAB_ADMISSION,
    )

    def api(path: str) -> tuple[int, Any]:
        return (204, None) if path.startswith("orgs/") else (404, None)

    assert ci_runner_trust.admit(source, "light", api, ["nestorcolt"]).runner == "anton-oss-light"
    moved = ci_runner_trust.LAB_ADMISSION.replace("refs/heads/dev", ref)
    copied = ci_runner_trust.Source(**{**source.__dict__, "workflow_ref": moved})
    assert ci_runner_trust.admit(copied, "light", api, ["nestorcolt"]).runner == "ubuntu-latest"
