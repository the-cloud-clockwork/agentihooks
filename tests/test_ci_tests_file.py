import copy
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_jobs, ci_lab_admission, ci_runner_trust, ci_tests_file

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
    subprocess.run(["git", "branch", "-f", "dev", dev], check=True)
    graded = commit({file: FILES[file] + "# edited\n"} if file else {})
    changed = [f"{FOLDER}/{file}"] if copy == "own" else []
    assert ci_tests_file.choose(graded) == (copy, changed)
    assert ci_tests_file.differing(graded, dev) == changed


def test_a_file_only_one_commit_calls_counts_as_changed(commit: Commit) -> None:
    dev = commit(FILES)
    graded = commit({"inner.yml": "jobs:\n  c:\n    uses: ./.github/workflows/new.yml\n", "new.yml": "jobs: {}\n"})
    assert ci_tests_file.differing(graded, dev) == [f"{FOLDER}/inner.yml", f"{FOLDER}/new.yml"]


def test_the_same_commit_never_differs_and_a_short_id_is_refused() -> None:
    assert ci_tests_file.differing("a" * 40, "a" * 40) == []
    with pytest.raises(ValueError, match="full commit ids"):
        ci_tests_file.differing("dev", "a" * 40)


@pytest.mark.parametrize(("changed", "chosen"), [([], "dev"), (["a.yml"], "own")])
def test_choose_writes_the_copy_for_the_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: list[str], chosen: str
) -> None:
    monkeypatch.setattr(ci_tests_file, "choose", lambda graded: ("own" if changed else "dev", changed))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    assert ci_tests_file.main(["--graded", "a" * 40]) == 0
    assert (tmp_path / "output").read_text() == f"copy={chosen}\n"


def _policy() -> dict[str, Any]:
    return json.loads((ROOT / FOLDER / "trusted-actors.json").read_text())


def _split() -> dict[str, dict[Any, Any]]:
    needs: Job = {"needs": [ci_tests_file.ADMISSION], "runs-on": "${{ needs.lab-admission.outputs.standard }}"}
    admission = {ci_tests_file.ADMISSION: copy.deepcopy(ci_tests_file.ADMISSION_JOB)}
    trigger = copy.deepcopy(ci_tests_file.TRIGGER_JOBS)
    read = {"contents": "read"}
    smoke = {"uses": f"./{FOLDER}/smoke.yml"}
    return {
        ci_tests_file.TRIGGER: {"name": "Tests", "on": "push", "permissions": read, "jobs": trigger},
        ci_tests_file.JOBS: {
            "name": "Tests jobs",
            "on": "workflow_call",
            "jobs": {**admission, "unit": {**needs, "steps": []}, "smoke": smoke},
        },
        "smoke.yml": {"on": "workflow_call", "jobs": {**admission, "run": {**needs, "steps": []}}},
    }


def test_the_view_reads_the_two_files_as_one_workflow() -> None:
    runner = ci_runner_trust.selector(_policy(), "anton-oss", queue=True, trusted_reruns=True)
    job = {"runs-on": runner, "steps": []}
    split = _split()
    before = copy.deepcopy(split)
    assert ci_tests_file.view(split, _policy()) == {
        "test.yml": {
            "name": "Tests",
            "on": "push",
            "permissions": {"contents": "read"},
            "jobs": {"unit": job, "smoke": {"uses": f"./{FOLDER}/smoke.yml"}},
        },
        "smoke.yml": {"on": "workflow_call", "jobs": {"run": job}},
    }
    assert split == before
    assert ci_tests_file.problems(split) == []


def test_a_workflow_that_does_not_call_the_jobs_file_reads_as_it_is() -> None:
    plain = {"test.yml": {"on": "push", "jobs": {"unit": {"runs-on": "ubuntu-latest"}}}}
    assert ci_tests_file.view(plain, _policy()) == plain
    assert ci_tests_file.problems(plain) == []


def test_load_reads_the_joined_workflow_and_any_file_beside_it(tmp_path: Path) -> None:
    folder = tmp_path / FOLDER
    folder.mkdir(parents=True)
    split = _split()
    for name, workflow in split.items():
        (folder / name).write_text(json.dumps(workflow))
    (folder / "trusted-actors.json").write_text(json.dumps(_policy()))
    (folder / "broken.yml").write_text("jobs: [")
    joined = ci_tests_file.view(split, _policy())
    assert ci_tests_file.load(tmp_path) == joined["test.yml"]
    assert ci_tests_file.load(tmp_path, "smoke.yml") == joined["smoke.yml"]
    assert ci_tests_file.load(tmp_path, ci_tests_file.JOBS) == split[ci_tests_file.JOBS]
    assert ci_tests_file.jobs_path(tmp_path) == folder / ci_tests_file.JOBS


def _input(split: dict[str, Any]) -> None:
    split["smoke.yml"]["jobs"]["run"]["runs-on"] = "${{ inputs.runner || needs.lab-admission.outputs.light }}"


def _unneeded(split: dict[str, Any]) -> None:
    split["smoke.yml"]["jobs"]["run"]["needs"] = []


def _foreign(split: dict[str, Any]) -> None:
    split["smoke.yml"]["jobs"]["lab-admission"]["steps"][0]["with"]["repository"] = "outsider/agentihooks"


def _inherit(split: dict[str, Any]) -> None:
    split["tests-jobs.yml"]["jobs"]["smoke"]["secrets"] = "inherit"


def _missing(split: dict[str, Any]) -> None:
    del split["tests-jobs.yml"]


def _label(split: dict[str, Any]) -> None:
    split["tests-jobs.yml"]["jobs"]["unit"]["runs-on"] = "anton-oss"


def _open(split: dict[str, Any]) -> None:
    split["tests-jobs.yml"]["on"] = {"workflow_call": None, "pull_request_target": None}


def _beside(split: dict[str, Any]) -> None:
    split["test.yml"]["jobs"]["leak"] = {"runs-on": "anton-oss-light", "steps": [{"run": "env"}]}


def _gate(split: dict[str, Any]) -> None:
    split["test.yml"]["jobs"]["required"]["steps"][0]["run"] = "true"


def _choice(split: dict[str, Any]) -> None:
    split["test.yml"]["jobs"]["tests"]["if"] = "true"


def _wider(split: dict[str, Any]) -> None:
    split["test.yml"]["jobs"]["tests"]["permissions"] = "write-all"


def _spelled(split: dict[str, Any]) -> None:
    calls = {"uses": "./.github/workflows/./tests-jobs.yml", "permissions": "write-all"}
    split["test.yml"]["jobs"] = {"tests": calls}


def _lane(split: dict[str, Any]) -> None:
    split["tests-jobs.yml"]["concurrency"] = "x"


def _elsewhere(split: dict[str, Any]) -> None:
    call = {"uses": ci_tests_file.DEV_CALL, "secrets": "inherit"}
    split["other.yml"] = {"on": "push", "jobs": {"tests": call}}


def _unreviewed(job: str, uses: str) -> str:
    return f"{job}: only a reviewed job hands on every secret, and its call of {uses} is not one"


def _token(split: dict[str, Any]) -> None:
    split["test.yml"]["permissions"] = "write-all"


def _environment(split: dict[str, Any]) -> None:
    split["test.yml"]["env"] = {"BASH_ENV": "x"}


REVIEWED = "test.yml: the jobs beside the call and the call itself differ from the reviewed ones"
PLAIN = "test.yml: the workflow sets only its triggers, its concurrency and read access to contents"


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (_input, "smoke.yml/run: a job takes its runner from its own file's admission output alone"),
        (_unneeded, "smoke.yml/run: a job takes its runner from its own file's admission output alone"),
        (_label, "tests-jobs.yml/unit: a job takes its runner from its own file's admission output alone"),
        (_foreign, "smoke.yml/lab-admission: the admission job differs from the reviewed one"),
        (_inherit, _unreviewed("tests-jobs.yml/smoke", "./.github/workflows/smoke.yml")),
        (_open, "tests-jobs.yml: the jobs file runs only when it is called"),
        (_missing, "test.yml: the workflow calls tests-jobs.yml, which is missing"),
        (_beside, REVIEWED),
        (_gate, REVIEWED),
        (_choice, REVIEWED),
        (_wider, REVIEWED),
        (_spelled, REVIEWED),
        (_lane, "tests-jobs.yml: the jobs file sets only its name, its call, its permissions and its jobs"),
        (_elsewhere, _unreviewed("other.yml/tests", ci_tests_file.DEV_CALL)),
        (_token, PLAIN),
        (_environment, PLAIN),
    ],
)
def test_a_wiring_the_view_would_hide_is_refused(edit: Callable[[dict[str, Any]], None], problem: str) -> None:
    split = _split()
    edit(split)
    assert problem in ci_tests_file.problems(split)


def test_a_runner_read_from_an_admission_the_file_lacks_is_refused() -> None:
    split = _split()
    del split["smoke.yml"]["jobs"]["lab-admission"]
    assert "smoke.yml/run: the file has no admission job to take a runner from" in ci_tests_file.problems(split)


def test_runner_trust_refuses_an_unreviewed_inherit_without_the_joined_view() -> None:
    call = {"uses": ci_tests_file.OWN_CALL, "secrets": "inherit"}
    raw = {"brain-smoke.yml": {"on": "push", "jobs": {"tests-own": call}}, "tests-jobs.yml": {"jobs": {}}}
    assert _unreviewed("brain-smoke.yml/tests-own", ci_tests_file.OWN_CALL) in ci_runner_trust.check(raw, _policy())
    assert ci_tests_file.inherit_problems({"test.yml": {"jobs": ci_tests_file.TRIGGER_JOBS}}) == []


@pytest.mark.parametrize(
    "call",
    [
        '    uses: "./.github/workflows/smoke.yml"\n',
        "    uses: ./.github/workflows/smoke.yml # smoke\n",
        "    {uses: ./.github/workflows/smoke.yml}\n",
    ],
)
def test_a_call_the_comparison_cannot_follow_stops_it(commit: Commit, call: str) -> None:
    dev = commit(FILES)
    graded = commit({ci_tests_file.JOBS: f"jobs:\n  a:\n{call}"})
    with pytest.raises(ValueError, match="in a spelling the comparison cannot follow"):
        ci_tests_file.differing(graded, dev)


def test_the_comparison_follows_every_local_call_of_the_workflows() -> None:
    for path in sorted((ROOT / FOLDER).glob("*.yml")):
        jobs = (yaml.safe_load(path.read_text()) or {}).get("jobs") or {}
        local = [str(job["uses"]) for job in jobs.values() if str(job.get("uses", "")).startswith(".")]
        assert [f"./{found}" for found in ci_tests_file.LOCAL.findall(path.read_text())] == local, path.name


def test_no_file_that_may_admit_declares_a_secret_its_caller_could_name() -> None:
    present = [ROOT / FOLDER / name for name in ci_lab_admission.COMPARES if (ROOT / FOLDER / name).is_file()]
    assert present
    for path in present:
        workflow = yaml.safe_load(path.read_text())
        assert "secrets" not in (workflow[True]["workflow_call"] or {}), path.name


@pytest.mark.parametrize(
    ("chosen", "dev", "own", "green"),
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
    chosen: str, dev: tuple[str, str], own: tuple[str, str], green: bool
) -> None:
    [step] = ci_tests_file.TRIGGER_JOBS["required"]["steps"]
    env = {"COPY": chosen, "DEV": dev[0], "DEV_GATE": dev[1], "OWN": own[0], "OWN_GATE": own[1]}
    assert set(step["env"]) == set(env)
    done = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert (done.returncode == 0) is green, done.stdout


def _row(name: str, conclusion: str | None = "success") -> Job:
    status = "completed" if conclusion else "in_progress"
    return {"name": name, "status": status, "conclusion": conclusion, "run_attempt": 1}


def _read(rows: list[Job], *called: dict[str, str]) -> list[tuple[str, str | None]]:
    found = ci_jobs.logical(rows, lambda: {"path": ci_jobs.TESTS_WORKFLOW, "referenced_workflows": list(called)})
    return sorted((str(row["name"]), row["conclusion"]) for row in found)


CALLED = [
    _row("choose"),
    _row("tests", "skipped"),
    _row("tests / lab-admission"),
    _row("tests / semgrep / lab-admission"),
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
    assert ("lab-admission", "failure") in _read([_row("tests / lab-admission", "failure")], DEV)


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


def test_another_workflow_that_calls_the_jobs_file_is_no_tests_run() -> None:
    run = {"path": ".github/workflows/other.yml", "referenced_workflows": [OWN]}
    assert ci_jobs.logical(CALLED, lambda: run) == CALLED


@pytest.mark.parametrize("extra", [_row("tests / unit (3.12, 1)", "failure"), _row("unit (3.12, 1)", "failure")])
def test_a_job_listed_twice_never_reads_as_one(extra: Job) -> None:
    rows = [*CALLED, extra]
    assert _read(rows, DEV) == sorted((str(row["name"]), row["conclusion"]) for row in rows)


def test_a_carried_job_inside_the_called_file_reads_under_its_own_name() -> None:
    executor = {"path": ci_jobs.EXECUTOR, "ref": ci_jobs.EXECUTOR_REF, "sha": "e" * 40}
    rows = [_row("tests / smoke / admission"), _row("tests / smoke / execute_job", "failure")]
    assert _read(rows, DEV, executor) == [("smoke", "failure")]


def test_reports_name_a_job_of_the_called_file_by_its_own_name() -> None:
    assert ci_jobs.caller("tests / unit (3.12, 1)") == "unit (3.12, 1)"
    assert ci_jobs.caller("tests / smoke / execute_job") == "smoke"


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
    path = ci_jobs.TESTS_WORKFLOW
    runs = [
        {"path": path, "referenced_workflows": [DEV]},
        {"path": path, "referenced_workflows": [OWN]},
        {"path": path, "referenced_workflows": [{**DEV, "ref": "refs/tags/dev"}]},
        {"path": ".github/workflows/other.yml", "referenced_workflows": [OWN]},
    ]
    body = json.dumps({"cases": cases, "runs": runs})
    done = subprocess.run(["node", "-e", script], input=body, capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == [ci_jobs.logical(rows, lambda run=run: run) for run in runs for rows in cases]


def test_the_admission_job_reads_devs_policy_and_no_secret_or_input() -> None:
    job = ci_tests_file.ADMISSION_JOB
    assert job["runs-on"] == "ubuntu-latest"
    assert "secrets" not in json.dumps(job) and "inputs" not in json.dumps(job)
    policy, decide = job["steps"]
    assert (policy["with"]["repository"], policy["with"]["ref"]) == (ci_tests_file.REPOSITORY, "dev")
    checked = set(policy["with"]["sparse-checkout"].split())
    assert checked >= {"/scripts/ci_lab_admission.py", "/scripts/ci_tests_file.py", f"/{ci_runner_trust.ACTORS}"}
    assert decide["env"] == {"JOB_WORKFLOW_REF": "${{ job.workflow_ref }}", "LOADED": "${{ job.workflow_sha }}"}


OPERATOR, APP, OTHER, QUEUE = "nestorcolt", "tcc-main-ci[bot]", "outsider", "github-merge-queue[bot]"
OURS = ci_lab_admission.REPOSITORY
CALLED_FILE = f"{OURS}/{FOLDER}/semgrep.yml@refs/heads/dev"


@pytest.mark.parametrize(
    ("changes", "head", "admitted"),
    [
        ({}, None, True),
        ({"GITHUB_ACTOR": APP, "GITHUB_TRIGGERING_ACTOR": OPERATOR}, None, True),
        ({"GITHUB_ACTOR": OTHER}, None, False),
        ({"GITHUB_TRIGGERING_ACTOR": OTHER}, None, False),
        ({"GITHUB_ACTOR": "", "GITHUB_TRIGGERING_ACTOR": ""}, None, False),
        ({"GITHUB_EVENT_NAME": "pull_request"}, OURS, True),
        ({"GITHUB_EVENT_NAME": "pull_request"}, "outsider/agentihooks", False),
        ({"GITHUB_EVENT_NAME": "pull_request"}, None, False),
        ({"GITHUB_EVENT_NAME": "pull_request", "GITHUB_ACTOR": OTHER}, OURS, False),
        ({"GITHUB_EVENT_NAME": "pull_request_target"}, OURS, False),
        ({"GITHUB_REPOSITORY": "outsider/agentihooks"}, None, False),
        ({"GITHUB_ACTOR": QUEUE, "GITHUB_TRIGGERING_ACTOR": QUEUE}, None, True),
        ({"GITHUB_ACTOR": QUEUE, "GITHUB_TRIGGERING_ACTOR": OPERATOR}, None, True),
        ({"GITHUB_ACTOR": QUEUE, "GITHUB_TRIGGERING_ACTOR": OTHER}, None, False),
        ({"GITHUB_ACTOR": QUEUE, "GITHUB_TRIGGERING_ACTOR": QUEUE, "GITHUB_REF": "refs/heads/x"}, None, False),
        ({"GITHUB_ACTOR": QUEUE, "GITHUB_TRIGGERING_ACTOR": QUEUE, "GITHUB_EVENT_NAME": "merge_group"}, None, True),
        ({"JOB_WORKFLOW_REF": CALLED_FILE.replace("heads/dev", "pull/7/merge")}, None, False),
        ({"JOB_WORKFLOW_REF": CALLED_FILE.replace("heads/dev", "tags/dev")}, None, False),
        ({"JOB_WORKFLOW_REF": CALLED_FILE.replace("the-cloud-clockwork", "outsider")}, None, False),
        ({"JOB_WORKFLOW_REF": CALLED_FILE.replace("semgrep.yml", "proofs.yml")}, None, False),
        ({"JOB_WORKFLOW_REF": ""}, None, False),
    ],
)
def test_only_the_protected_identities_on_devs_copy_reach_a_home_lab_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, str], head: str | None, admitted: bool
) -> None:
    event, output = tmp_path / "event.json", tmp_path / "output"
    event.write_text(json.dumps({"pull_request": {"head": {"repo": {"full_name": head} if head else None}}}))
    run = {
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_ACTOR": OPERATOR,
        "GITHUB_TRIGGERING_ACTOR": OPERATOR,
        "GITHUB_REPOSITORY": OURS,
        "GITHUB_REF": "refs/heads/dev",
        "GITHUB_SHA": "a" * 40,
        "LOADED": "a" * 40,
        "JOB_WORKFLOW_REF": CALLED_FILE,
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_OUTPUT": str(output),
        **changes,
    }
    for name, value in run.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(ROOT)
    assert ci_lab_admission.main() == 0
    standard = "anton-oss-queue" if run["GITHUB_EVENT_NAME"] == "merge_group" else "anton-oss"
    labels = ["anton-oss-light", standard, "anton-oss-batch"] if admitted else ["ubuntu-latest"] * 3
    assert output.read_text().splitlines() == [
        f"{pool}={label}" for pool, label in zip(ci_lab_admission.POOLS, labels, strict=True)
    ]


@pytest.mark.parametrize(("ref", "refused"), [("dev", True), ("pull/7/merge", True), (None, False)])
def test_only_the_jobs_files_admission_refuses_other_files_than_the_graded_commit_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ref: str | None, refused: bool
) -> None:
    compared: list[tuple[str, str]] = []

    def differing(graded: str, loaded: str) -> list[str]:
        compared.append((graded, loaded))
        return ["changed.yml"]

    monkeypatch.setattr(ci_tests_file, "differing", differing)
    (tmp_path / "event.json").write_text("{}")
    run = {
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_ACTOR": OPERATOR,
        "GITHUB_TRIGGERING_ACTOR": OPERATOR,
        "GITHUB_REPOSITORY": OURS,
        "GITHUB_REF": "refs/tags/v1",
        "GITHUB_SHA": "a" * 40,
        "LOADED": "d" * 40,
        "JOB_WORKFLOW_REF": f"{OURS}/{JOBS}@refs/{'heads/' if ref == 'dev' else ''}{ref}" if ref else CALLED_FILE,
        "GITHUB_EVENT_PATH": str(tmp_path / "event.json"),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
    }
    for name, value in run.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(ROOT)
    assert ci_lab_admission.main() == refused
    assert compared == ([("a" * 40, "d" * 40)] if refused else [])
    assert (tmp_path / "output").exists() is not refused
