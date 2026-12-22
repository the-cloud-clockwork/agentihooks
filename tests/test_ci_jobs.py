import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import (
    ci_branch_plan,
    ci_gate_queue,
    ci_gate_shards,
    ci_jobs,
    ci_launch_hotfix,
    ci_lost_runner,
    ci_minutes,
    ci_queue_order,
    ci_queue_retry,
    ci_runner_trust,
    ci_tests_start,
    ci_watcher_drops,
    gate_required_status,
)
from scripts.ci_budget import GATE, defects
from scripts.ci_budget import jobs as budget_jobs
from scripts.gates import reruns
from scripts.swarm import promotion_watch, queue_exit, run_wait, staged_compatibility
from scripts.swarm.store import SwarmError

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
Job = dict[str, Any]
CALLED: list[Job] = [{"path": ci_jobs.EXECUTOR, "ref": ci_jobs.EXECUTOR_REF, "sha": "f" * 40}]
LOCAL: list[Job] = [
    {"path": "the-cloud-clockwork/agentihooks/.github/workflows/semgrep.yml@dev", "ref": "refs/heads/dev"}
]
OUTSIDERS: dict[str, list[Job]] = {
    "no reusable workflow": [],
    "a local workflow": LOCAL,
    "another branch of the executor": [{**CALLED[0], "ref": "refs/heads/dev"}],
    "a tag named main": [{**CALLED[0], "ref": "refs/tags/main"}],
    "an outsider's copy": [{**CALLED[0], "path": ci_jobs.EXECUTOR.replace("the-cloud-clockwork", "outsider")}],
}
PARTS = [
    job
    for job in yaml.safe_load((WORKFLOWS / "protected-execution.yml").read_text())["jobs"]
    if job != ci_jobs.ADMISSION
]
OLD, RENAMED, OUTSIDE = "old", "renamed", "outside"


def job(name: str, conclusion: str | None = "success", **fields: Any) -> Job:
    status = "completed" if conclusion else "in_progress"
    return {"id": 7, "name": name, "status": status, "conclusion": conclusion, "run_attempt": 1, **fields}


def behind(row: Job, part: str = "execute_job") -> list[Job]:
    """The entries GitHub lists for the same job once it runs behind the protected executor."""
    name = row["name"]
    skipped = [job(f"{name} / {other}", "skipped", id=900 + n) for n, other in enumerate(PARTS) if other != part]
    return [job(f"{name} / admission", id=800), *skipped, {**row, "name": f"{name} / {part}"}]


def listing(form: str, *rows: Job) -> tuple[list[Job], dict[str, Any]]:
    """The jobs of one run in the old form, the renamed form, or the renamed form in a run that never called it."""
    if form == OLD:
        return list(rows), {"id": 5, "referenced_workflows": LOCAL}
    entries = [entry for row in rows for entry in behind(row)]
    return entries, {"id": 5, "referenced_workflows": CALLED if form == RENAMED else LOCAL}


def shown(jobs: list[Job]) -> list[tuple[str, str | None]]:
    return [(row["name"], row["conclusion"]) for row in jobs]


def test_the_rule_names_the_executor_the_runner_trust_module_admits() -> None:
    assert ci_jobs.EXECUTOR == ci_runner_trust.EXECUTOR_CALL
    assert ci_runner_trust.EXECUTOR.endswith(f"@{ci_jobs.EXECUTOR_REF}")


def test_every_job_of_the_executor_matches_the_rule_and_no_called_workflow_names_a_job_like_one() -> None:
    assert all(ci_jobs.caller(f"unit (3.12, 1) / {part}") == "unit (3.12, 1)" for part in [*PARTS, "admission"])
    for path in WORKFLOWS.glob("*.yml"):
        workflow = yaml.safe_load(path.read_text())
        if path.name.startswith("protected-execution") or "workflow_call" not in (workflow.get(True) or {}):
            continue
        names = [str(spec.get("name", name)) for name, spec in workflow["jobs"].items()]
        assert not [name for name in names if ci_jobs.caller(f"x / {name}") == "x"], path.name


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled", "timed_out", None])
def test_a_job_behind_the_executor_reads_as_the_job_that_calls_it(part: str, conclusion: str | None) -> None:
    row = job("hierarchy-cpu / load (1)", conclusion, runner_name="r1")
    [found] = ci_jobs.logical(behind(row, part), lambda: {"referenced_workflows": CALLED})
    assert found == {**row, "protected": True}


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
def test_a_refused_admission_is_the_jobs_own_result(conclusion: str) -> None:
    entries = [job("lint / admission", conclusion), *(job(f"lint / {part}", "skipped") for part in PARTS)]
    assert shown(ci_jobs.logical(entries, lambda: {"referenced_workflows": CALLED})) == [("lint", conclusion)]


def test_a_run_cancelled_before_any_recipe_started_reads_as_cancelled() -> None:
    entries = [job("lint / admission"), *(job(f"lint / {part}", "cancelled") for part in PARTS)]
    assert shown(ci_jobs.logical(entries, lambda: {"referenced_workflows": CALLED})) == [("lint", "cancelled")]


@pytest.mark.parametrize("skipped", [0, len(PARTS)])
@pytest.mark.parametrize("admission", [None, "success"])
def test_a_job_whose_recipe_has_not_started_waits_and_never_reads_as_passed(
    admission: str | None, skipped: int
) -> None:
    entries = [
        job("lint / admission", admission, runner_name="hosted", runner_id=3),
        *(job(f"lint / {part}", "skipped") for part in PARTS[:skipped]),
    ]
    [found] = ci_jobs.logical(entries, lambda: {"referenced_workflows": CALLED})
    assert (found["name"], found["status"], found["conclusion"]) == ("lint", "queued", None)
    assert found["runner_name"] is found["runner_id"] is None


@pytest.mark.parametrize("called", OUTSIDERS.values(), ids=OUTSIDERS)
def test_the_same_names_in_a_run_that_never_called_the_executor_stay_as_they_are(called: list[Job]) -> None:
    entries = behind(job(GATE))
    assert ci_jobs.logical(entries, lambda: {"referenced_workflows": called}) == entries


@pytest.mark.parametrize(
    "entries",
    [
        [job(f"{GATE} / execute_job")],
        [*behind(job(GATE)), job(GATE, "failure")],
        [*behind(job(GATE)), job(f"{GATE} / execute_job")],
        [*behind(job(GATE)), job(f"{GATE} / other")],
        [job(f"{GATE} / admission"), job(f"{GATE} / execute_job"), job(f"{GATE} / execute", "failure")],
    ],
    ids=["no admission", "beside the plain job", "entry twice", "beside a foreign job", "two recipes ran"],
)
def test_entries_that_are_not_one_executor_call_never_become_the_job(entries: list[Job]) -> None:
    assert ci_jobs.logical(entries, lambda: {"referenced_workflows": CALLED}) == entries


def test_the_run_is_read_only_when_a_job_has_the_executors_form() -> None:
    rows = [job("unit (3.12, 1)"), job("semgrep / semgrep"), {"id": 3}]
    assert ci_jobs.logical(rows, lambda: pytest.fail("the run was read")) == rows


def test_each_attempt_of_a_run_folds_on_its_own() -> None:
    entries = [*behind(job("lint", "failure")), *({**row, "run_attempt": 2} for row in behind(job("lint")))]
    assert shown(ci_jobs.logical(entries, lambda: {"referenced_workflows": CALLED})) == [
        ("lint", "failure"),
        ("lint", "success"),
    ]


def test_the_promotion_scripts_hold_the_same_rule() -> None:
    waiting = [job("a / admission", None), job("b / admission"), job("b / execute", "skipped")]
    entries = [
        *behind(job("unit (3.12, 1)", "failure")),
        *waiting,
        job("c / execute_job"),
        *behind(job("d")),
        job("d"),
        job("e"),
    ]
    script = (
        f"const {{ logicalJobs }} = require({json.dumps(str(ROOT / '.github/scripts/executor_jobs.cjs'))});"
        "const { jobs, runs } = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        "Promise.all(runs.map(run => logicalJobs(jobs, async () => run)))"
        ".then(found => console.log(JSON.stringify(found)));"
    )
    runs: list[Job] = [{}, *({"referenced_workflows": called} for called in [CALLED, *OUTSIDERS.values()])]
    body = json.dumps({"jobs": entries, "runs": runs})
    done = subprocess.run(["node", "-e", script], input=body, capture_output=True, text=True, check=True)
    fields = ("name", "status", "conclusion", "protected", "id")
    expected = [ci_jobs.logical(entries, lambda run=run: run) for run in runs]
    assert [[[row.get(key) for key in fields] for row in found] for found in json.loads(done.stdout)] == [
        [[row.get(key) for key in fields] for row in found] for found in expected
    ]
    assert [found == entries for found in expected] == [run.get("referenced_workflows") != CALLED for run in runs]


def _budget_api(monkeypatch: pytest.MonkeyPatch, jobs: list[Job], run: dict[str, Any]) -> list[str]:
    calls: list[str] = []

    def api(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args[0])
        path, _, query = args[0].partition("?")
        if not path.endswith("/jobs"):
            assert path == "repos/o/r/actions/runs/5"
            return subprocess.CompletedProcess(args, 0, json.dumps(run), "")
        size, page = (int(part.partition("=")[2]) for part in query.split("&"))
        return subprocess.CompletedProcess(args, 0, json.dumps({"jobs": jobs[(page - 1) * size : page * size]}), "")

    monkeypatch.setattr(budget_jobs, "gh_api", api)
    return calls


@pytest.mark.parametrize("endpoint", ["repos/o/r/actions/runs/5/jobs", "repos/o/r/actions/runs/5/attempts/1/jobs"])
def test_the_shared_reader_pages_past_a_hundred_entries_and_folds_them(
    monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    rows = [job(f"unit (3.12, {shard})", id=shard) for shard in range(1, 21)]
    jobs, run = listing(RENAMED, *rows)
    assert len(jobs) > 300
    calls = _budget_api(monkeypatch, jobs, run)
    assert shown(budget_jobs.read_jobs(endpoint, 100)) == shown(rows)
    assert calls.count("repos/o/r/actions/runs/5") == 1


def test_the_shared_reader_tries_the_run_again_after_a_server_error(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs, run = listing(RENAMED, job("reuse"))
    _budget_api(monkeypatch, jobs, run)
    served = budget_jobs.gh_api
    faults = [subprocess.CalledProcessError(1, "gh", stderr="HTTP 502")]

    def flaky(args: list[str], **kwargs: Any) -> Any:
        if not args[0].endswith("/actions/runs/5"):
            return served(args, **kwargs)
        if faults:
            raise faults.pop()
        return served(args, **kwargs)

    monkeypatch.setattr(budget_jobs, "gh_api", flaky)
    monkeypatch.setattr(budget_jobs.time, "sleep", lambda _: None)
    assert shown(budget_jobs.read_jobs("repos/o/r/actions/runs/5/jobs")) == [("reuse", "success")]


def _read(monkeypatch: pytest.MonkeyPatch, form: str, *rows: Job) -> list[Job]:
    _budget_api(monkeypatch, *listing(form, *rows))
    return budget_jobs.read_jobs("repos/o/r/actions/runs/5/attempts/1/jobs", 100)


def _queue_jobs(monkeypatch: pytest.MonkeyPatch, form: str) -> list[Job]:
    names = ["select", "split (3.12)", "test-count (3.12)", "shard-check (3.12)", "coverage-ratchet", "unit (3.12, 1)"]
    skipped = [job(name, "skipped") for name in ("unit-lost", "unit rerun")]
    return _read(monkeypatch, form, *(job(name) for name in names)) + skipped


@pytest.mark.parametrize("form", [OLD, RENAMED])
def test_the_queue_gate_passes_the_same_run_in_both_forms(monkeypatch: pytest.MonkeyPatch, form: str) -> None:
    jobs = _queue_jobs(monkeypatch, form)
    assert ci_gate_queue.verify(jobs, [1]) is True
    assert ci_gate_shards.ready(jobs, [1]) is True


def test_the_queue_gate_refuses_lookalikes_from_a_run_that_never_called_the_executor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = _queue_jobs(monkeypatch, OUTSIDE)
    assert ci_gate_shards.ready(jobs, [1]) is False
    with pytest.raises(ValueError, match="Unplanned original shard|Duplicate queue job"):
        ci_gate_queue.verify(jobs, [1])


@pytest.mark.parametrize("form", [OLD, RENAMED])
def test_the_queue_gate_refuses_a_failed_shard_in_both_forms(monkeypatch: pytest.MonkeyPatch, form: str) -> None:
    with pytest.raises(ValueError, match="Original shard did not pass"):
        ci_gate_queue.verify(_read(monkeypatch, form, job("unit (3.12, 1)", "failure")), [1])


@pytest.mark.parametrize(("form", "assigned"), [(OLD, True), (RENAMED, True), (OUTSIDE, False)])
def test_the_next_queue_group_is_admitted_on_the_same_runner_assignment(
    monkeypatch: pytest.MonkeyPatch, form: str, assigned: bool
) -> None:
    held = {"runner_id": 4, "started_at": "2026-12-22T01:00:00Z"}
    names = ["collect (3.12)", "test-count (3.12)", "split (3.12)", "unit (3.12, 1)"]
    jobs = _read(monkeypatch, form, *(job(name, **held) for name in names))
    assert ci_queue_order.assigned(jobs, {"unit (3.12, 1)"}) is assigned


@pytest.mark.parametrize("conclusion", ["success", "failure"])
@pytest.mark.parametrize("form", [OLD, RENAMED, OUTSIDE])
def test_gate_required_follows_the_aggregator_in_both_forms_only(
    monkeypatch: pytest.MonkeyPatch, form: str, conclusion: str
) -> None:
    jobs, run = listing(form, job(GATE, conclusion, check_suite={"id": 70}))

    def api(endpoint: str) -> dict[str, Any]:
        if "/workflows/test.yml/runs?" in endpoint:
            return {"workflow_runs": [{**run, "check_suite_id": 70}]}
        if "/check-runs?" in endpoint:
            return {"check_runs": [row for row in jobs if row["name"] == GATE]}
        page = int(endpoint.rpartition("&page=")[2])
        return {"jobs": jobs[(page - 1) * ci_jobs.PAGE : page * ci_jobs.PAGE]}

    monkeypatch.setattr(gate_required_status, "_api", api)
    graded = gate_required_status._result(gate_required_status.aggregator_run("o/r", "h"))
    assert gate_required_status.decide("success", graded) == ("pending" if form == OUTSIDE else conclusion)


@pytest.mark.parametrize(
    ("form", "conclusion", "green"),
    [
        (OLD, "success", True),
        (RENAMED, "success", True),
        (OUTSIDE, "success", False),
        (OLD, "failure", False),
        (RENAMED, "failure", False),
    ],
)
def test_the_launch_hotfix_grade_reads_the_heads_gate_in_both_forms_only(
    form: str, conclusion: str, green: bool
) -> None:
    jobs, run = listing(form, *(job(f"lint ({n})", id=n) for n in range(4)), job(GATE, conclusion))

    def gh(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if "/check-runs?" in argv[2]:
            out = "\n".join(str(row["conclusion"]) for row in jobs if row["name"] == GATE)
        elif "/workflows/test.yml/runs?" in argv[2]:
            out = json.dumps({"workflow_runs": [run]})
        else:
            page = int(argv[2].rpartition("&page=")[2])
            out = json.dumps({"jobs": jobs[(page - 1) * ci_jobs.PAGE : page * ci_jobs.PAGE]})
        return subprocess.CompletedProcess(argv, 0, out, "")

    assert ci_launch_hotfix.head_green("o/r", "h", gh) is green


@pytest.mark.parametrize(("form", "allowed"), [(OLD, True), (RENAMED, True), (OUTSIDE, False)])
def test_a_staged_contract_job_counts_in_both_forms_only(form: str, allowed: bool) -> None:
    jobs, run = listing(form, *(job(f"contract ({n})", id=n, head_sha="h") for n in range(8)))
    jobs = [{**row, "id": n, "head_sha": "h"} for n, row in enumerate(jobs)]

    def read(path: str) -> dict[str, Any]:
        if "/jobs?" not in path:
            return run
        page = int(path.rpartition("&page=")[2])
        return {"total_count": len(jobs), "jobs": jobs[(page - 1) * 100 : page * 100]}

    def check() -> None:
        staged_compatibility.contracts({"contracts": ["contract (7)"]}, "repos/o/r/actions/runs/5", "h", read)

    if allowed:
        check()
    else:
        with pytest.raises(SwarmError, match="missing successful contract jobs"):
            check()


def _retry_api(jobs: list[Job], run: dict[str, Any], log: str) -> Callable[..., str]:
    def api(path: str, *_: str) -> str:
        if path.endswith("/annotations"):
            return "[]"
        if path.endswith("/logs"):
            return log
        if "/jobs?" not in path:
            return json.dumps(run)
        page = int(path.partition("&page=")[2] or 1)
        return json.dumps({"total_count": len(jobs), "jobs": jobs[(page - 1) * 100 : page * 100]})

    return api


LOST = "##[error]The runner has received a shutdown signal"


@pytest.mark.parametrize(
    ("form", "log", "retried"),
    [(OLD, LOST, True), (RENAMED, LOST, True), (OUTSIDE, LOST, False), (RENAMED, "##[error]exit code 1.", False)],
)
def test_a_lost_shard_requeues_in_both_forms_only(
    monkeypatch: pytest.MonkeyPatch, form: str, log: str, retried: bool
) -> None:
    passed = [job(f"unit (3.12, {shard})") for shard in range(1, 9)]
    jobs, run = listing(form, *passed, job("unit (3.12, 9)", "failure"), job("coverage-ratchet", "failure"))
    monkeypatch.setattr(ci_queue_retry, "_api", _retry_api(jobs, run, log))
    failed = ci_queue_retry.failed_jobs("o/r", 5)
    workflow = yaml.safe_load(ci_queue_retry.WORKFLOW.read_text())
    group = {"event": "merge_group", "conclusion": "failure", "run_attempt": 1}
    assert ci_queue_retry.decide(group, failed, workflow)[0] is retried


@pytest.mark.parametrize(("form", "stuck"), [(OLD, True), (RENAMED, True), (OUTSIDE, False)])
def test_a_run_waiting_on_a_lost_shard_is_stalled_in_both_forms_only(
    monkeypatch: pytest.MonkeyPatch, form: str, stuck: bool
) -> None:
    started = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    lost = job("unit (3.12, 1)", None, runner_name="gone", started_at=started)
    jobs, run = listing(form, lost, job("coverage-ratchet", None, status="queued"))
    monkeypatch.setattr(ci_lost_runner, "run_state", lambda repo, run_id: run)
    monkeypatch.setattr(ci_lost_runner, "_api", lambda *_: "\n".join(json.dumps(row) for row in jobs))
    workflow = yaml.safe_load(ci_queue_retry.WORKFLOW.read_text())
    found = ci_lost_runner.assess("o/r", {"id": 5}, workflow, timedelta(minutes=10), lambda _: set())
    assert found[0] is stuck


@pytest.mark.parametrize(("form", "drops"), [(OLD, [5]), (RENAMED, [5]), (OUTSIDE, [])])
def test_a_watcher_only_drop_counts_in_both_forms_only(form: str, drops: list[int]) -> None:
    jobs, run = listing(form, job(GATE, "failure"), job("Queue gate summary", "cancelled"), job("lint"))

    def api(*args: str) -> str:
        path = args[1] if args[0] == "--paginate" else args[0]
        if "/workflows/" in path:
            return "5"
        if path.endswith("/annotations"):
            return "[]"
        return "\n".join(json.dumps(row) for row in jobs) if "/jobs?" in path else json.dumps(run)

    assert ci_watcher_drops.count("o/r", "2026-12-22", api)["drops"] == drops


@pytest.mark.parametrize("form", [OLD, RENAMED])
def test_a_red_gate_summary_alone_never_fails_a_cancelled_group(monkeypatch: pytest.MonkeyPatch, form: str) -> None:
    rows = [job(f"unit (3.12, {shard})") for shard in range(1, 40)]
    jobs, run = listing(form, *rows, job(queue_exit.SUMMARY, "failure"))
    item = {**run, "conclusion": "cancelled"}

    def rest(path: str, _: Any) -> dict[str, Any]:
        page = int(path.rpartition("&page=")[2])
        return {"total_count": len(jobs), "jobs": jobs[(page - 1) * 100 : page * 100]}

    monkeypatch.setattr(queue_exit.merge_queue, "rest", rest)
    assert queue_exit._failed("o/r", item, subprocess.run) is False
    assert shown(queue_exit._requeue_jobs("o/r", item, subprocess.run) or [])[-1] == (queue_exit.SUMMARY, "failure")


def test_a_lookalike_gate_summary_fails_a_cancelled_group(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs, run = listing(OUTSIDE, job(queue_exit.SUMMARY, "failure"))
    monkeypatch.setattr(queue_exit.merge_queue, "rest", lambda *_: {"total_count": len(jobs), "jobs": jobs})
    assert queue_exit._failed("o/r", {**run, "conclusion": "cancelled"}, subprocess.run) is True


@pytest.mark.parametrize(("form", "failed"), [(OLD, ["lint"]), (RENAMED, ["lint"]), (OUTSIDE, ["lint / execute_job"])])
def test_the_promotion_watch_and_the_overrun_finding_name_the_same_jobs(form: str, failed: list[str]) -> None:
    jobs, run = listing(form, job("lint", "failure"), job(GATE, "failure"))

    def gh(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        out = "\n".join(json.dumps(row) for row in jobs) if "/jobs?" in argv[2] else json.dumps(run)
        return subprocess.CompletedProcess(argv, 0, out, "")

    found = promotion_watch.jobs("/repo", 5, gh)
    assert [name for name in promotion_watch.failed_jobs(found) if GATE not in name] == failed
    assert any(row["name"] == GATE for row in defects._jobs("/repo", 5, gh)) is (form != OUTSIDE)


@pytest.mark.parametrize("form", [RENAMED, OUTSIDE])
def test_a_shard_that_hides_its_test_step_stops_branch_reuse(monkeypatch: pytest.MonkeyPatch, form: str) -> None:
    jobs, run = listing(form, job("unit (3.12, 1)", "failure", steps=[]))

    def api(endpoint: str) -> bytes:
        return json.dumps({"jobs": jobs} if "/jobs?" in endpoint else {"artifacts": []}).encode()

    monkeypatch.setattr(ci_branch_plan, "_api", api)
    run = {**run, "run_attempt": 1}
    if form == RENAMED:
        with pytest.raises(ci_branch_plan.Barrier, match="ran behind the protected executor"):
            ci_branch_plan._listing("repos/o/r/actions", run)
    else:
        assert ci_branch_plan._listing("repos/o/r/actions", run)[1] == set()


def test_the_wait_the_rerun_budget_and_the_tests_check_read_past_a_hundred_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [*(job(f"lint ({n})") for n in range(100)), *behind(job("unit (3.12, 1)", "failure"))]

    def page(endpoint: str) -> list[Job]:
        start = (int(endpoint.partition("&page=")[2] or 1) - 1) * 100
        return rows[start : start + 100]

    monkeypatch.setattr(run_wait, "_api", lambda endpoint, caller: {"jobs": page(endpoint)})
    assert run_wait._failed_jobs("o/r", "5") == "; failed jobs: unit (3.12, 1) failure"

    def gh(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, json.dumps({"jobs": page(argv[2])}), "")

    assert reruns.gh_jobs(reruns.Target(run="5", repo="o/r"), gh) == rows
    tests = {"id": 9, "path": ci_tests_start.WORKFLOW, "event": "pull_request", "head_sha": "h"}
    links = [{"details_url": None}] * 100 + [{"details_url": "https://github.com/o/r/actions/runs/9/job/1"}]

    def api(endpoint: str) -> dict[str, Any]:
        if "/check-runs?" not in endpoint:
            return tests
        start = (int(endpoint.partition("&page=")[2] or 1) - 1) * 100
        return {"check_runs": links[start : start + 100]}

    monkeypatch.setattr(ci_tests_start, "_api", api)
    assert ci_tests_start._checked_runs("o/r", "h", "pull_request", set()) == [tests]


def test_the_minutes_report_sums_a_moved_job_under_its_own_name() -> None:
    assert ci_minutes.job_name("unit (3.12, 1) / execute_job") == ci_minutes.job_name("unit (3.12, 1)") == "unit"


def test_the_carrier_step_is_the_one_the_executor_runs() -> None:
    steps = yaml.safe_load((WORKFLOWS / "protected-execution.yml").read_text())["jobs"]["execute_job"]["steps"]
    assert ci_jobs.CARRIER_STEP in [f"Run {step.get('uses')}" for step in steps]


@pytest.mark.parametrize(
    ("command", "polls"),
    [('{"job": "test/check", "needs": ${{ toJSON(needs) }}}', True), ('{"job": "test/lint"}', False), ("{}", False)],
)
def test_a_carried_job_polls_when_its_composite_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, polls: bool
) -> None:
    for name, run in (("check", "python -m scripts.ci_gate_shards"), ("lint", "ruff check")):
        action = tmp_path / ".github/jobs/test" / name / "action.yml"
        action.parent.mkdir(parents=True)
        action.write_text(yaml.safe_dump({"runs": {"steps": [{"uses": "actions/checkout@v4"}, {"run": run}]}}))
    monkeypatch.chdir(tmp_path)
    call = {"uses": ci_jobs.EXECUTOR, "with": {"command": command}}
    assert ci_queue_retry.polling_jobs({"jobs": {"check": call}}) == ({"check"} if polls else set())


@pytest.mark.parametrize(
    ("protected", "step", "tests"),
    [
        (False, promotion_watch.TEST_STEP, {"tests/test_a.py::test_b"}),
        (True, ci_jobs.CARRIER_STEP, {"tests/test_a.py::test_b"}),
        (False, ci_jobs.CARRIER_STEP, set()),
    ],
)
def test_the_promotion_watch_reads_the_failed_tests_of_a_carried_shard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protected: bool, step: str, tests: set[str]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    steps = [{"name": step, "conclusion": "failure"}]
    shard = job("unit (3.12, 1)", "failure", protected=protected, steps=steps)

    def gh(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "FAILED tests/test_a.py::test_b - AssertionError\n", "")

    assert promotion_watch.failing_tests(str(tmp_path), shard, gh) == tests
    causes = [(shard["name"], "red")]
    grouped = [name for name, _ in promotion_watch.test_causes(causes, {shard["name"]: shard}, str(tmp_path), gh)]
    assert grouped == ([f"unit test {test}" for test in tests] or [shard["name"]])


@pytest.mark.parametrize(("protected", "lost"), [(True, True), (False, False)])
def test_a_carried_shard_that_never_finished_its_step_lost_its_runner(protected: bool, lost: bool) -> None:
    steps = [{"name": ci_jobs.CARRIER_STEP, "conclusion": None}]
    assert promotion_watch.runner_lost(job("unit (3.12, 1)", "failure", protected=protected, steps=steps), "") is lost


@pytest.mark.parametrize(("protected", "found"), [(True, True), (False, False)])
def test_a_carried_sonar_job_reads_as_superseded_by_its_own_message(protected: bool, found: bool) -> None:
    steps = [{"name": ci_jobs.CARRIER_STEP, "conclusion": "failure"}]
    sonar = job("sonar", "failure", protected=protected, steps=steps, check_run_url="https://api.github.com/x/1")

    def gh(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        note = {"annotation_level": "failure", "message": promotion_watch.SUPERSEDED}
        return subprocess.CompletedProcess(argv, 0, json.dumps(note), "")

    assert promotion_watch.superseded("/repo", sonar, gh) is found


@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled"])
def test_split_follows_a_collect_job_behind_the_executor(tmp_path: Path, conclusion: str) -> None:
    steps = yaml.safe_load(ci_queue_retry.WORKFLOW.read_text())["jobs"]["split"]["steps"]
    [guard] = [step for step in steps if step.get("name") == "Require successful early collection"]
    for poll, state in enumerate((None, conclusion), start=1):
        body = json.dumps({"jobs": behind(job("collect (3.12)", state))})
        (tmp_path / f"{poll}.json").write_text(body)
    (tmp_path / "run.json").write_text(json.dumps({"referenced_workflows": CALLED}))
    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "gh").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$*" == *--jq* ]]; then printf x >> "$PAGES/calls"; exit 0; fi\n'
        'if [[ "$*" == */jobs* ]]; then cat "$PAGES/$(wc -c < "$PAGES/calls").json"; else cat "$PAGES/run.json"; fi\n'
    )
    (binary / "sleep").write_text("#!/usr/bin/env bash\n")
    for stub in binary.iterdir():
        stub.chmod(0o755)
    (binary / "python").symlink_to(sys.executable)
    env = {
        **os.environ,
        "PATH": f"{binary}:{os.environ['PATH']}",
        "PAGES": str(tmp_path),
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ID": "5",
        "GH_TOKEN": "app",
        "COLLECTION_JOB": "collect (3.12)",
        "COLLECTION_STEP": guard["env"]["COLLECTION_STEP"],
    }
    done = subprocess.run(
        ["bash", "-e", "-c", guard["run"]], env=env, cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert (done.returncode == 0) is (conclusion == "success"), done.stderr
    assert (tmp_path / "calls").read_text() == "xx"
