"""A fix whose whole landing lives in CI files closes on a green dev run of each job it changed, and on nothing less."""

from typing import Any

import pytest

from scripts import ci_test_plan
from scripts.swarm import close_steps, fresh_proof, merge_queue, store, tests_only_proof
from scripts.tick.deadline import Deadline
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

    class Timed(Deadline):
        @classmethod
        def after(cls, seconds: float, **_: Any) -> Deadline:
            return Deadline(clock[0] + seconds, lambda: clock[0])

    def shared() -> StoreDouble:
        return client

    def answer(path: str) -> Any:
        clock[0] += 1
        found = read(path)
        return {"workflow_runs": ended} if found == {"workflow_runs": [github.run]} else found

    monkeypatch.setattr(store, "shared_client", shared)
    monkeypatch.setattr(tests_only_proof, "Deadline", Timed)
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
