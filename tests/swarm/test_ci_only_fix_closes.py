"""A fix whose whole landing lives in CI files closes on a green dev run of each job it changed, and on nothing less."""

import json
import os
import subprocess
from typing import Any

import pytest
import yaml

from scripts import ci_test_plan
from scripts.feature_checks import close_search_bounded
from scripts.swarm import close_steps, fresh_proof, merge_queue, store, tests_only_proof
from tests.store_double import StoreDouble
from tests.swarm.landed_scripts import EARLIER, SHA, GitHub, checkout

pytestmark = pytest.mark.unit

COMMIT = f"https://github.com/{fresh_proof.PACKAGE}/commit/{SHA}"
CHECK = "registered fresh session check"
GUARDED = ".github/workflows/protected.yml"
WORKFLOW, CALLED = ".github/workflows/proofs.yml", ".github/workflows/short.yml"
ACTION, INNER, JOB = (
    ".github/actions/cache/action.yml",
    ".github/actions/save/action.yml",
    ".github/jobs/a/b/action.yml",
)
DATA = ".github/runner-classes.json"
WAITS = "needs a green dev run that executed "
PATTERNS = f"{WAITS}job patterns of {WORKFLOW} before it closes"
GUARD = "on: workflow_call\njobs: {admission: {steps: []}, execute: {needs: admission, steps: []}}\n"
USES = "o/r/.github/workflows/protected.yml@main"


def workflow(patterns: str = "steps: []", rest: str = "", on: str = "workflow_dispatch") -> str:
    return f"on: {on}\n{rest}\njobs:\n  lint: {{steps: []}}\n  patterns: {{{patterns}}}\n"


NOW, BEFORE = workflow("timeout-minutes: 20, steps: []"), workflow()


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    """A landing that changed the job patterns of a workflow, and a dev run after it in which that job is green."""
    found = GitHub({"runtime.py": "", WORKFLOW: NOW}, "proofs.yml", "patterns")
    found.changed, found.before = [WORKFLOW], {WORKFLOW: BEFORE}

    def answer(*args: Any) -> None:
        return None

    def unloaded(*args: Any) -> bool:
        return False

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        return found.download(reader, path, deadline=deadline)

    monkeypatch.setattr(fresh_proof, "_read", found.read)
    monkeypatch.setattr(fresh_proof, "_unloaded", unloaded)
    monkeypatch.setattr(store, "shared_client", answer)
    monkeypatch.setattr(ci_test_plan, "find_record", answer)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)
    return found


def refusal() -> str:
    return fresh_proof.require(None, "sw", {"id": "t1", "change": "fix", "pr_url": COMMIT})


def rows(github: GitHub, **conclusions: str) -> None:
    github.jobs = [{"name": name.replace("__", " / "), "conclusion": ended} for name, ended in conclusions.items()]


@pytest.mark.parametrize("ended", ["skipped", "cancelled", "failure"])
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_changed_job_that_did_not_pass_holds_the_fix_and_is_named(github: GitHub, ended: str) -> None:
    rows(github, lint="success", patterns=ended)
    assert PATTERNS in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_changed_workflow_with_no_run_since_holds_the_fix_and_names_the_job(github: GitHub) -> None:
    github.comparison = "behind"
    assert PATTERNS in refusal()


@pytest.mark.parametrize("script", ["scripts/product.py", "hooks/guard.py", "profiles/engineer/CLAUDE.md"])
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_one_script_beside_the_workflow_asks_for_a_session_check(github: GitHub, script: str) -> None:
    github.sources[script] = ""
    github.changed.append(script)
    assert CHECK in refusal()
    assert script in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_green_run_of_the_changed_job_closes_the_fix_though_another_job_is_red(github: GitHub) -> None:
    rows(github, lint="failure", patterns="success")
    assert refusal() == ""


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_the_files_beside_the_workflow_need_no_run_of_their_own(github: GitHub) -> None:
    github.changed += [DATA, "changelog.d/fix.md", "docs/page.md", "feature-map.d/entry.json"]
    assert refusal() == ""


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_job_changed_by_an_earlier_commit_of_the_task_is_asked_for(github: GitHub) -> None:
    github.first, github.changed = [WORKFLOW], ["changelog.d/fix.md"]
    assert refusal() == ""
    assert any(f"ref={EARLIER}%5E" in path for path in github.reads)
    rows(github, patterns="skipped")
    assert PATTERNS in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_test_that_reads_the_workflow_does_not_stand_in_for_its_job(
    github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    consumer = {"units": [], "files": [WORKFLOW]}

    def record(*args: Any) -> tuple[str, dict[str, Any]]:
        return "record", {"units": [], "tests": {"tests/test_example.py::test_one": consumer}}

    monkeypatch.setattr(ci_test_plan, "find_record", record)
    rows(github, patterns="skipped")
    assert PATTERNS in refusal()
    assert not any("/artifacts" in path for path in github.reads)


@pytest.mark.parametrize(("ended", "closes"), [("success", True), ("failure", False)])
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_every_leg_of_a_changed_job_must_pass(github: GitHub, ended: str, closes: bool) -> None:
    github.jobs = [
        {"name": "patterns (one, 1)", "conclusion": "success"},
        {"name": "patterns (two, 2)", "conclusion": ended},
    ]
    assert (refusal() == "") is closes


GATE = ".github/workflows/test.yml"
RERUN = f"job unit-rerun of {GATE}"
LIMITS = """
on: {merge_group: {types: [checks_requested]}, workflow_dispatch: {}}
jobs:
  admission:
    if: github.event_name == 'workflow_dispatch' && !(github.ref == 'refs/heads/dev' && github.run_attempt == 1)
    steps: []
  queue-order:
    if: github.event_name == 'merge_group'
    steps: []
  unit:
    name: unit (${{ matrix.python-version }}, ${{ matrix.shard }})
    if: ${{ !cancelled() && (github.event_name != 'merge_group' || needs.queue-order.result == 'success') && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && fromJSON(needs.lab-authority.outputs.authoritative || '{}')['unit'] != true }}
    needs: [admission, queue-order]
    timeout-minutes: MINUTES
    steps: []
  unit-lost:
    if: ${{ !cancelled() && github.event_name == 'merge_group' && (needs.unit.result == 'failure' || needs.unit.result == 'cancelled') }}
    needs: [unit]
    steps: []
  unit-rerun:
    name: unit-rerun (${{ matrix.shard }})
    if: ${{ !cancelled() && needs.unit-lost.result == 'success' }}
    needs: [unit-lost]
    timeout-minutes: RETRY
    steps: []
"""


def limits(github: GitHub, minutes: int, ended: str) -> None:
    """The landing 4a42f12ba5 with the conditions of its jobs: the limit of unit-rerun rose, that of unit to minutes."""
    now, before = LIMITS.replace("RETRY", "38"), LIMITS.replace("RETRY", "28").replace("MINUTES", "28")
    github.sources, github.before = {GATE: now.replace("MINUTES", str(minutes))}, {GATE: before}
    github.workflow, github.changed = "test.yml", [GATE]
    github.jobs = [
        {"name": "unit (3.12, 1)", "conclusion": "success"},
        {"name": "unit (3.12, 2)", "conclusion": ended},
        {"name": "unit-rerun", "conclusion": "skipped"},
    ]


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_changed_job_only_the_merge_queue_starts_is_named_and_not_waited_for(
    github: GitHub, caplog: pytest.LogCaptureFixture
) -> None:
    limits(github, 38, "success")
    assert refusal() == ""
    assert RERUN in caplog.text


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_red_job_beside_one_only_the_merge_queue_starts_holds_the_fix(github: GitHub) -> None:
    limits(github, 38, "failure")
    waits, _, rest = refusal().partition(" before it closes")
    assert waits.endswith(f"{WAITS}job unit of {GATE}")
    assert RERUN in rest


@pytest.mark.parametrize("beside", [[], ["tests/test_example.py"]], ids=["alone", "beside-a-test"])
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_landing_of_only_jobs_the_merge_queue_starts_stays_refused(github: GitHub, beside: list[str]) -> None:
    limits(github, 28, "success")
    github.changed += beside
    assert CHECK in refusal()
    assert f"{RERUN} (left out" in refusal()


QUEUE, SKIPPING = "github.event_name == 'merge_group'", "steps: [], if: \"github.event_name == 'merge_group'\""


def conditioned(github: GitHub, needs: str, condition: str) -> str:
    """The refusal of a landing that changed the green job lint and the skipped job patterns under this condition."""
    jobs = (
        f"queue: {{{SKIPPING}}}\n  late: {{needs: queue, steps: []}}\n  lint: {{steps: [], timeout-minutes: MINUTES}}"
    )
    text = (
        f"on: push\njobs:\n  {jobs}\n  patterns:\n    timeout-minutes: MINUTES\n    needs: {needs}\n"
        f"    if: {json.dumps(condition)}\n    steps: []\n"
    )
    github.sources[WORKFLOW], github.before[WORKFLOW] = text.replace("MINUTES", "20"), text.replace("MINUTES", "10")
    rows(github, lint="success", patterns="skipped")
    return refusal()


@pytest.mark.parametrize(
    ("needs", "condition"),
    [
        ("[]", QUEUE),
        ("[]", "${{ github.event_name == 'MERGE_GROUP' }}"),
        ("[]", "github.event_name == 'pull_request' || github.event_name == 'merge_group'"),
        ("[]", f"always() && {QUEUE}"),
        ("[]", f"(failure() || cancelled()) && {QUEUE}"),
        ("queue", ""),
        ("[lint, queue]", "github.event_name != 'pull_request'"),
        ("late", ""),
        ("late", "!cancelled() && needs.late.result == 'success'"),
        ("[lint, queue]", "always() && needs.lint.result == 'success' && needs.queue.result != 'skipped'"),
    ],
)
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_condition_no_event_of_a_dev_run_meets_leaves_the_job_out(github: GitHub, needs: str, condition: str) -> None:
    assert conditioned(github, needs, condition) == ""


@pytest.mark.parametrize(
    ("needs", "condition"),
    [
        ("[]", ""),
        ("[]", "github.event_name != 'merge_group'"),
        ("[]", f"{QUEUE} || github.event_name == 'schedule'"),
        ("[]", "failure()"),
        ("[]", "cancelled()"),
        ("lint", "needs.lint.result == 'failure' && failure()"),
        ("queue", "always()"),
        ("queue", "!cancelled() && needs.queue.result == 'skipped'"),
        ("[]", f"contains(github.event_name, 'merge') && {QUEUE}"),
        ("[]", f"inputs.queue && {QUEUE}"),
        ("[]", f"{QUEUE} &&"),
        ("[]", f"${{{{ {QUEUE} }}}} now"),
        ("absent", "always() && needs.absent.result == 'success'"),
        ("patterns", "needs.patterns.result == 'success'"),
    ],
)
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_job_a_dev_run_may_start_or_whose_condition_is_unread_is_still_waited_for(
    github: GitHub, needs: str, condition: str
) -> None:
    assert PATTERNS in conditioned(github, needs, condition)


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_condition_with_too_many_cases_is_still_waited_for(github: GitHub) -> None:
    needed = [f"one{number}" for number in range(40)]
    asked = " && ".join(f"needs.{name}.result != 'failure'" for name in needed)
    assert PATTERNS in conditioned(github, f"[{', '.join(needed)}]", f"always() && {asked} && {QUEUE}")


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_green_action_does_not_stand_in_for_the_changed_jobs(github: GitHub) -> None:
    text = using("./.github/actions/cache") + f"  queue: {{{SKIPPING}}}\n"
    github.sources |= {ACTION: action(), WORKFLOW: text}
    github.before[WORKFLOW] = using("./.github/actions/cache")
    github.changed = [WORKFLOW, ACTION]
    github.jobs[0]["steps"] = [{"name": "Use it", "conclusion": "success"}]
    assert CHECK in refusal()
    assert f"job queue of {WORKFLOW}" in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_new_workflow_needs_each_of_its_jobs(github: GitHub) -> None:
    github.rows[WORKFLOW] = {"status": "added"}
    github.before.clear()
    assert f"{WAITS}job lint of {WORKFLOW} before" in refusal()
    rows(github, lint="success", patterns="success")
    assert refusal() == ""


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_change_outside_the_jobs_needs_a_run_with_no_red_job(github: GitHub) -> None:
    github.sources[WORKFLOW] = workflow(rest="env: {MODE: strict}")
    assert refusal() == ""
    rows(github, lint="failure", patterns="success")
    assert f"{WAITS}{WORKFLOW} before" in refusal()
    rows(github, lint="skipped", patterns="skipped")
    assert f"{WAITS}{WORKFLOW} before" in refusal()


@pytest.mark.parametrize(
    ("ended", "closes"),
    [
        ({"execute": "success", "other": "skipped"}, True),
        ({"execute": "skipped"}, False),
        ({"execute": "cancelled"}, False),
        ({"execute": "success", "other": "failure"}, False),
    ],
)
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_changed_job_that_calls_a_workflow_counts_by_its_last_jobs(
    github: GitHub, ended: dict[str, str], closes: bool
) -> None:
    github.sources[GUARDED] = GUARD
    github.sources[WORKFLOW] = workflow(f"uses: {USES}")
    rows(github, patterns__admission="success", **{f"patterns__{name}": how for name, how in ended.items()})
    assert (refusal() == "") is closes


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_job_of_a_called_workflow_counts_in_the_run_of_its_caller(github: GitHub) -> None:
    github.sources = {CALLED: workflow("timeout-minutes: 5, steps: []", on="workflow_call"), WORKFLOW: NOW}
    github.sources[WORKFLOW] = workflow(f"uses: ./{CALLED}")
    github.changed, github.before = [CALLED], {CALLED: workflow(on="workflow_call")}
    rows(github, patterns__lint="success", patterns__patterns="skipped")
    assert f"job patterns of {CALLED}" in refusal()
    rows(github, patterns__lint="success", patterns__patterns="success")
    assert refusal() == ""


def action(*steps: str) -> str:
    return f"runs: {{using: composite, steps: [{', '.join(steps)}]}}\n"


def using(text: str, rest: str = "") -> str:
    return workflow(f"steps: [{rest}{{name: Use it, uses: {text}}}]")


@pytest.mark.parametrize("step", ["success", "skipped"])
@pytest.mark.parametrize("through", [False, True], ids=["straight", "through-another-action"])
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_changed_action_counts_through_a_job_that_uses_it(github: GitHub, step: str, through: bool) -> None:
    github.sources |= {ACTION: action("{uses: ./.github/actions/save}"), INNER: action()}
    github.sources[WORKFLOW] = using("./.github/actions/cache")
    github.changed = [INNER if through else ACTION]
    github.jobs[0]["steps"] = [{"name": "Use it", "conclusion": step}]
    waits = f"{WAITS}{github.changed[0]} before"
    assert refusal() == "" if step == "success" else waits in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_changed_job_action_counts_through_the_caller_that_names_it(github: GitHub) -> None:
    command = """uses: o/r/.github/workflows/protected.yml@main, with: {command: '{"job": "a/b", "minutes": 5}'}"""
    github.sources |= {GUARDED: GUARD, JOB: action(), WORKFLOW: workflow(command)}
    github.changed = [JOB]
    rows(github, patterns__admission="success", patterns__execute="skipped")
    assert f"{WAITS}{JOB} before" in refusal()
    rows(github, patterns__admission="success", patterns__execute="success")
    assert refusal() == ""


@pytest.mark.parametrize(
    "text",
    [
        workflow(),
        using(
            "./.github/actions/cache", "{uses: actions/checkout@v4, with: {ref: '${{ inputs.head || github.sha }}'}}, "
        ),
        using("./head/.github/actions/cache", "{uses: actions/checkout@v4, with: {path: head, ref: other}}, "),
        workflow("name: '${{ inputs.job }}', steps: [{name: Use it, uses: ./.github/actions/cache}]"),
    ],
    ids=["used-by-nobody", "another-commit", "another-folder", "a-job-of-any-name"],
)
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_an_action_no_run_of_dev_can_show_asks_for_a_session_check(github: GitHub, text: str) -> None:
    github.sources |= {ACTION: action(), WORKFLOW: text}
    github.changed = [ACTION]
    github.jobs[0]["steps"] = [{"name": "Use it", "conclusion": "success"}]
    assert CHECK in refusal()
    assert ACTION in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_an_action_used_only_under_a_condition_of_another_proves_nothing(github: GitHub) -> None:
    github.sources |= {ACTION: action("{if: inputs.save, uses: ./.github/actions/save}"), INNER: action()}
    github.sources[WORKFLOW] = using("./.github/actions/cache")
    github.changed = [INNER]
    github.jobs[0]["steps"] = [{"name": "Use it", "conclusion": "success"}]
    assert CHECK in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_ci_data_file_alone_asks_for_a_session_check(github: GitHub) -> None:
    github.changed = [DATA, "changelog.d/fix.md"]
    assert CHECK in refusal()
    assert DATA in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_removed_workflow_is_not_waited_for_and_proves_nothing_alone(github: GitHub) -> None:
    github.rows[CALLED] = {"status": "removed"}
    github.changed.append(CALLED)
    assert refusal() == ""
    github.changed = [CALLED]
    assert CHECK in refusal()


@pytest.mark.parametrize("text", ["on: [", "on: push\n", workflow("timeout-minutes: 5", on="workflow_call")])
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_workflow_no_run_can_show_asks_for_a_session_check(github: GitHub, text: str) -> None:
    github.sources[WORKFLOW] = text
    assert CHECK in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_job_whose_whole_name_is_worked_out_in_the_run_asks_for_a_session_check(github: GitHub) -> None:
    github.sources[WORKFLOW] = workflow("name: \"${{ inputs.a && 'one' || 'two' }}\", steps: []")
    assert CHECK in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_workflow_github_did_not_return_is_asked_again(github: GitHub) -> None:
    github.before.clear()
    assert CHECK in refusal()
    github.before[WORKFLOW] = BEFORE
    assert refusal() == ""


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_the_changed_job_is_found_behind_many_runs_that_skip_it(
    github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each finished run is asked for its jobs once, so a later look costs the list of runs."""
    client, read = StoreDouble(), github.read
    ended = [{**github.run, "id": number} for number in range(100, 60, -1)]

    def shared() -> StoreDouble:
        return client

    def answer(path: str) -> Any:
        found = read(path)
        if "/actions/workflows/" in path and found["workflow_runs"]:
            return {"workflow_runs": ended}
        if "/jobs" in path:
            passed = "success" if f"/runs/{oldest}/" in path else "skipped"
            return {"jobs": [{"name": "patterns", "conclusion": passed}]}
        return found

    monkeypatch.setattr(store, "shared_client", shared)
    monkeypatch.setattr(fresh_proof, "_read", answer)
    oldest = 0
    assert PATTERNS in refusal()
    github.reads.clear()
    assert PATTERNS in refusal()
    assert not any("/jobs" in path for path in github.reads)
    oldest = 60
    ended.append({**github.run, "id": oldest})
    assert refusal() == ""


def many_runs(github: GitHub, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A hundred finished runs of the workflow, each at a commit of its own, and a clock every read moves by a
    second."""
    read, clock, client = github.read, [0.0], StoreDouble()
    ended = [{**github.run, "id": number, "head_sha": f"{number:040x}"} for number in range(400, 300, -1)]

    def shared() -> StoreDouble:
        return client

    def answer(path: str) -> Any:
        clock[0] += 1
        found = read(path)
        return {"workflow_runs": ended} if found == {"workflow_runs": [github.run]} else found

    monkeypatch.setattr(store, "shared_client", shared)
    monkeypatch.setattr(tests_only_proof, "Deadline", close_search_bounded.timed(clock))
    monkeypatch.setattr(fresh_proof, "_read", answer)
    return clock


@pytest.mark.feature("close-run-search-bounded")
def test_runs_older_than_the_landing_are_not_searched(github: GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    many_runs(github, monkeypatch)
    github.comparison = "behind"
    assert PATTERNS in refusal()
    assert not any("/jobs" in path for path in github.reads)
    assert sum("/compare/" in path for path in github.reads) == 1


@pytest.mark.feature("close-run-search-bounded")
def test_a_slow_search_is_answered_in_time_and_the_next_try_goes_on(
    github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = many_runs(github, monkeypatch)
    rows(github, patterns="skipped")
    slow = refusal()
    assert clock[0] < close_steps.STEP_SECONDS
    assert "run the same command again" in slow
    assert CHECK not in slow
    read = [path for path in github.reads if "/jobs" in path or "/compare/" in path]
    for _ in range(5):
        github.reads.clear()
        slow = refusal()
        assert not set(read) & set(github.reads)
        read += [path for path in github.reads if "/jobs" in path or "/compare/" in path]
    assert PATTERNS in slow


@pytest.fixture(scope="module")
def dev() -> dict[str, str]:
    return checkout()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_the_outage_rules_proof_job_of_this_repository_closes_on_its_own_run(
    github: GitHub, dev: dict[str, str]
) -> None:
    """Task t3332: one job of the proofs workflow and its runner class; a proof of another kind skips the job."""
    key = "outage-patterns"
    github.sources, github.changed = dev, [WORKFLOW, DATA, "changelog.d/fix.md"]
    github.before = {WORKFLOW: dev[WORKFLOW].replace(f"\n  {key}:\n", f"\n  {key}:\n    name: {key}\n")}
    assert github.before[WORKFLOW] != dev[WORKFLOW]
    github.jobs = [{"name": "tests leg 1", "conclusion": "success"}, {"name": key, "conclusion": "skipped"}]
    assert f"{WAITS}job {key} of {WORKFLOW} before it closes" in refusal()
    github.jobs[1]["conclusion"] = "success"
    assert refusal() == ""


def verdict(text: str, **results: str) -> str:
    """How the job landing of a proofs workflow ends on dev, where the type gate refuses, beside these results."""
    step = yaml.safe_load(text)["jobs"]["landing"]["steps"][0]
    passed = {name: "true" if name.endswith("ADMITTED") else "success" for name in step["env"]}
    values = {**passed, "TYPE": "failure", "ON_DEV": "true", **results}
    ran = subprocess.run(["bash", "-e", "-c", step["run"]], env={**os.environ, **values}, capture_output=True)
    return "failure" if ran.returncode else "success"


@pytest.mark.parametrize("half", ["success", "failure", "skipped"])
@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_a_task_that_changed_the_landing_proof_closes_on_its_dev_run(
    github: GitHub, dev: dict[str, str], half: str
) -> None:
    """Task t-landing-proof-second-job, run 53153492988: the verdict and one test half changed, and the half runs on
    dev."""
    before = dev[WORKFLOW]
    for key in ("landing", "landing-session-tests"):
        before = before.replace(f"\n  {key}:\n", f"\n  {key}:\n    name: {key}\n")
    github.sources, github.changed, github.before = dev, [WORKFLOW], {WORKFLOW: before}
    ended = verdict(dev[WORKFLOW], SESSION_TESTS=half)
    rows(github, **{"branch-type-gate": "failure", "landing-session-tests__execute_job": half, "landing": ended})
    jobs = f"job landing of {WORKFLOW} and job landing-session-tests of {WORKFLOW}"
    assert refusal() == "" if half == "success" else f"{WAITS}{jobs} before it closes" in refusal()


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
@pytest.mark.parametrize(
    ("path", "shown"),
    [
        (".github/actions/setup-uv/action.yml", True),
        (".github/jobs/proofs/mutation/action.yml", True),
        (".github/workflows/protected-execution.yml", False),
    ],
)
def test_a_ci_file_of_this_repository_waits_for_a_run_or_asks_for_a_session_check(
    github: GitHub, dev: dict[str, str], path: str, shown: bool
) -> None:
    github.sources, github.changed, github.jobs = dev, [path], []
    github.before = {path: "on: workflow_call\njobs: {}\n"}
    assert (WAITS if shown else CHECK) in refusal()
