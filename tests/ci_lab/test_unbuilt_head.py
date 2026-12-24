"""A head whose environment the lab's package cache cannot build ends at once: one refusal that names the missing
packages for every unit, none of the others tried."""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci_lab import lease_api, outcomes, queue, retry, scheduler, venvs, worker
from scripts.ci_lab.leases import Grant
from scripts.ci_lab.retry import Policy, UnitResult
from tests.ci_lab import test_venvs, test_worker
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, plan, pull_plan, ref, unit
from tests.ci_lab.test_scheduler import lab as _runs
from tests.ci_lab.test_worker import UNIT_A, Counted, Signer, found, pod

ample_memory_budget = test_worker.ample_memory_budget
clock = test_worker.clock
jobs = test_worker.jobs
lab = test_worker.lab
lease_url = test_worker.scheduler
sink = test_worker.sink
uv = test_venvs.uv
runs = _runs
JOB = "h1:test:a"
PACKAGES = ["tree-sitter", "mcp==2.0"]
REFUSED = "The lab refused this head: its environment needs packages the lab's package cache does not hold: "


def crashed(run: Run, grant: Grant, missing: object = None) -> lease_api.Reply:
    """Post a crash report the way a worker does, with the missing packages when any are given."""
    body = {"job": grant.job, "token": grant.token, "reason": "CannotRun: uv cache miss"}
    sent = json.dumps(body if missing is None else {**body, "missing": missing}).encode()
    return lease_api.respond(run.leases(100), Signer(""), "POST", "/crash", sent)


def summaries(run: Run, head: str) -> dict[str, str]:
    """Return the summary of the last check run posted for each gate of the head."""
    return {post[1]: post[4].summary for post in run.lab.poster.posts if post[0] == head}


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_the_first_unit_that_misses_a_package_refuses_every_unit_of_its_head_and_no_other_is_tried(
    runs: Callable[..., Run],
) -> None:
    units = tuple(unit(number) for number in range(4))
    run = runs({HEAD_A: pull_plan({"lint": units[:3], "docs": units[3:]}), HEAD_B: pull_plan({"lint": (unit(9),)})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.push(HEAD_B, lane="other", event="pull_request", action="synchronize")
    run.tick(1000)
    [grant] = run.lease()
    assert grant.head == HEAD_A

    assert crashed(run, grant, PACKAGES)[0] == 200
    actions = run.tick(1001)

    grade = run.grade(HEAD_A)
    assert {slot.outcome for slot in grade.units.values()} == {"unbuilt"}
    assert grade.conclusion == "neutral"
    assert f"refused {grade.run}: the package cache lacks tree-sitter, mcp==2.0" in actions
    shown = summaries(run, HEAD_A)
    for gate in ("lint", "docs", scheduler.REQUIRED):
        assert run.lab.poster.moves(HEAD_A, gate)[-1] == ("completed", "neutral")
        assert shown[gate].count(f"{REFUSED}tree-sitter, mcp==2.0.") == 1
        assert "lost by the lab" not in shown[gate]
    assert scheduler.summary(grade)["refusal"] == "tree-sitter, mcp==2.0"
    [other] = run.lease(slots=9)
    assert other.head == HEAD_B
    refused = found(run.engine.queue, grant.job)
    assert (refused.state, refused.attempts) == ("done", 0)
    assert all(run.store.get(item.kind, item.key) is None for item in units)


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_the_page_calls_each_unit_refused_and_the_record_of_the_tried_one_names_the_packages(
    runs: Callable[..., Run],
) -> None:
    tried, never = unit(1), unit(2)
    run = runs({HEAD_A: pull_plan({"lint": (tried, never)})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    [grant] = run.lease()
    crashed(run, grant, PACKAGES)
    run.tick(1001)

    folder = f"lab/grades/{run.grade(HEAD_A).run}"
    page = run.lab.objects.read(f"{folder}/checks/lint.txt").decode()
    first = tried if grant.unit.key == tried.key else never
    path = f"{folder}/units/{first.key}.json"
    record = json.loads(run.lab.objects.read(path))
    assert (record["outcome"], record["missing"]) == ("unbuilt", "tree-sitter, mcp==2.0")
    assert f"- refused (unbuilt) {first.kind} `{first.key}`: `{path}`\n" in page
    other = never if first is tried else tried
    assert f"- refused (unbuilt) {other.kind} `{other.key}`\n" in page


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_every_live_grade_of_the_head_ends_with_the_refusal(runs: Callable[..., Run]) -> None:
    run = runs({HEAD_A: plan({"lint": (unit(1), unit(2), unit(3))})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.push(HEAD_A, lane="dev")
    run.tick(1000)
    assert len(run.grades()) == 2
    [grant] = run.lease()
    crashed(run, grant, PACKAGES)

    run.tick(1001)
    run.tick(1002)

    for grade in run.grades():
        assert {slot.outcome for slot in grade.units.values()} == {"unbuilt"}
        assert grade.refusal == "tree-sitter, mcp==2.0"
        assert grade.conclusion
    assert run.lease(slots=9) == []
    assert run.lab.client.smembers(scheduler.LIVE) == set()


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_a_unit_still_running_when_its_head_is_refused_is_not_tried_again_once_its_lease_expires(
    runs: Callable[..., Run],
) -> None:
    run = runs({HEAD_A: pull_plan({"lint": (unit(1), unit(2))})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    running, missed = run.lease(slots=2, ttl_ms=100)
    crashed(run, missed, PACKAGES)
    run.tick(1001)

    run.tick(1200)

    assert found(run.engine.queue, running.job).state == "lost"
    assert run.lease(slots=9) == []
    assert {slot.outcome for slot in run.grade(HEAD_A).units.values()} == {"unbuilt"}


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_a_unit_that_already_ended_keeps_its_verdict_on_a_refused_head(runs: Callable[..., Run]) -> None:
    done, missed, never = unit(1), unit(2), unit(3)
    run = runs({HEAD_A: pull_plan({"lint": (done, missed, never)})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    [first] = run.lease()
    run.finish(first, outcomes.FAILED, {"seconds": 1.0})
    [second] = run.lease()
    crashed(run, second, PACKAGES)

    run.tick(1001)

    grade = run.grade(HEAD_A)
    assert sorted(slot.outcome for slot in grade.units.values()) == ["failed", "unbuilt", "unbuilt"]
    assert run.lab.poster.moves(HEAD_A, "lint")[-1] == ("completed", "failure")
    assert REFUSED in summaries(run, HEAD_A)["lint"]


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_a_crash_that_names_no_missing_package_is_still_tried_twice_and_refuses_nothing(
    runs: Callable[..., Run],
) -> None:
    crashing, other = unit(1), unit(2)
    run = runs({HEAD_A: pull_plan({"lint": (crashing, other)})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    [grant] = run.lease(ttl_ms=100)
    assert crashed(run, grant)[0] == 200
    run.tick(1050)
    assert found(run.engine.queue, grant.job).state == "leased"
    run.tick(1100)
    [again] = run.lease(ttl_ms=100)
    assert again.job == grant.job
    crashed(run, again, [])
    run.tick(1200)

    grade = run.grade(HEAD_A)
    outcome = {slot.job: slot.outcome for slot in grade.units.values()}
    assert outcome.pop(grant.job) == outcomes.LOST
    assert list(outcome.values()) == [""]
    assert grade.refusal == ""
    assert len(run.lease()) == 1


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_a_rerequest_grades_a_refused_head_again(runs: Callable[..., Run]) -> None:
    items = (unit(1), unit(2))
    run = runs({HEAD_A: pull_plan({"lint": items})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    first = run.grade(HEAD_A).run
    [grant] = run.lease()
    crashed(run, grant, PACKAGES)
    run.tick(1001)

    run.push(HEAD_A, event="check_run", action="rerequested")
    run.tick(2000)
    grants = run.lease(slots=2)
    assert len(grants) == 2
    for each in grants:
        run.finish(each, outcomes.PASSED, {"seconds": 1.0})
    run.tick(2001)

    again = run.engine.grade(f"{first}-2000")
    assert again is not None
    assert [again.units[ref(item)].outcome for item in items] == ["passed", "passed"]
    assert (again.conclusion, again.refusal) == ("success", "")


@pytest.mark.feature("lab-unbuilt-head-refused")
@pytest.mark.parametrize("missing", ["tree-sitter", [1], {"a": 1}])
def test_a_crash_report_with_malformed_packages_is_refused_and_ends_no_lease(
    runs: Callable[..., Run], missing: object
) -> None:
    run = runs({HEAD_A: pull_plan({"lint": (unit(1),)})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    [grant] = run.lease()
    assert crashed(run, grant, missing)[0] == 400
    assert found(run.engine.queue, grant.job).state == "leased"


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_only_the_live_lease_token_refuses_a_head(runs: Callable[..., Run]) -> None:
    run = runs({HEAD_A: pull_plan({"lint": (unit(1),)})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    [grant] = run.lease()
    assert crashed(run, replace(grant, token="other"), PACKAGES)[0] == 403
    assert found(run.engine.queue, grant.job).state == "leased"


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_a_refused_unit_is_never_retried_whatever_the_policy() -> None:
    assert retry.decide(UnitResult("unbuilt", 0), Policy(lost=3, failed=3)) == "final"
    assert not retry.red(UnitResult("unbuilt", 0))


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_a_worker_whose_cache_lacks_a_package_ends_its_lease_at_once_with_the_names(
    lease_url: str, lab: Counted, jobs: queue.Queue, tmp_path: Path, uv: test_venvs.Uv
) -> None:
    tree, build = test_venvs._tree(tmp_path), test_venvs._cached_build(tmp_path)
    baked = test_venvs._baked(tmp_path, None)
    uv.answer(code=1, step="pip", say=test_venvs.MISSES)

    def execute(lease: worker.Lease, root: Path) -> worker.Finished:
        venvs.venv_for(test_venvs.DIGEST, tree, tmp_path / "venvs", build, baked)
        raise AssertionError("the build passed")

    jobs.enqueue([UNIT_A], "h1", {})
    refused = pod(lease_url, {"test": execute}, tmp_path)
    refused.run_once()

    assert refused.drain() == []
    job = found(jobs, JOB)
    assert (job.state, job.outcome, job.attempts) == ("done", "unbuilt", 0)
    assert job.crash == (
        "uncached-dependency, bumped==2.1.0, newer==9.9, http://index/files/partial-1.0-py3-none-any.whl"
    )


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_a_node_that_never_finished_warming_refuses_no_head(
    lease_url: str, lab: Counted, jobs: queue.Queue, tmp_path: Path, uv: test_venvs.Uv
) -> None:
    tree, build = test_venvs._tree(tmp_path), test_venvs._cached_build(tmp_path)
    baked = test_venvs._baked(tmp_path, None)
    (tmp_path / "node" / "warmed-lock").unlink()

    def execute(lease: worker.Lease, root: Path) -> worker.Finished:
        venvs.venv_for(test_venvs.DIGEST, tree, tmp_path / "venvs", build, baked)
        raise AssertionError("the build passed")

    jobs.enqueue([UNIT_A], "h1", {})
    crashing = pod(lease_url, {"test": execute}, tmp_path)
    crashing.run_once()

    assert crashing.drain() == []
    assert found(jobs, JOB).state == "leased"
    assert "uv cache miss: the node uv cache" in found(jobs, JOB).crash
