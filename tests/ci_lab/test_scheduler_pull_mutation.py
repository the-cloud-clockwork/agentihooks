import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.manifests import FetchPending, FetchUnanswered
from scripts.ci_lab.queue import GATE
from scripts.ci_lab.units import Priority
from scripts.ci_lab.worktrees import Mirror
from scripts.ci_mutation import scope
from scripts.dep_manifest import _git
from scripts.storage.errors import StoreSilent
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_scheduler import BASE, HEAD_A, HEAD_B, TREE, Run, plan, pull_plan, scrape, unit
from tests.ci_lab.test_scheduler import lab as lab
from tests.ci_lab.test_scheduler import staticless as staticless

HEAD_M = "9" * 40
TRACED = ["tests/test_beta.py"]
COVERED = {fixtures.SECOND: [fixtures.SECOND_TEST]}
MUTATION_JOBS = ("mutation-plan", "mutation-stats", "mutation")
NEWER = "LIMIT = 1\n\n\n" + fixtures.ALPHA.replace("return 1", "return 4")


@dataclass
class Waiting(fixtures.Port):
    error: Exception | None = None

    def manifests(self, repo: str, commits: Sequence[str]) -> dict[str, Any] | None:
        self.asked.append((repo, list(commits)))
        if self.error is not None:
            raise self.error
        return None


@pytest.mark.feature("lab-scheduler-mutation-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", [Priority.HOTFIX, Priority.PULL_REQUEST])
def test_a_hotfix_or_pull_request_head_names_the_mutants_of_each_changed_function(
    tmp_path: Path, tier: Priority
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    port = fixtures.Port(fixtures.SUITE_MANIFEST)
    found = port.expander(tmp_path).expand(suite.request(tier))
    mutation = fixtures._mutation_gates(suite, suite.head, {"scripts/alpha.py": [6]}, TRACED, COVERED)
    assert {job: found.gates.get(job) for job in mutation} == mutation
    assert "unit" not in found.gates
    assert (port.asked, port.looked) == ([(suite.remote, [suite.base, suite.seed])], [])
    assert list((tmp_path / "stores").iterdir()) == [fixtures._store(tmp_path, suite)]


@pytest.mark.feature("lab-scheduler-mutation-units")
@pytest.mark.usefixtures("staticless")
def test_a_plant_pull_request_head_runs_its_test_units_and_names_the_mutants_of_each_changed_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[Mapping[str, str]] = []
    contents = scheduler.MirrorExpander._contents

    def counted(expander: scheduler.MirrorExpander, mirror: Mirror, files: Mapping[str, str]) -> dict[str, bytes]:
        reads.append(files)
        return contents(expander, mirror, files)

    monkeypatch.setattr(scheduler.MirrorExpander, "_contents", counted)
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    port = fixtures.Port(fixtures.SUITE_MANIFEST)
    found = port.expander(tmp_path).expand(replace(suite.request(Priority.PULL_REQUEST), plant=True))
    mutation = fixtures._mutation_gates(suite, suite.head, {"scripts/alpha.py": [6]}, TRACED, COVERED)
    assert mutation
    assert {job: found.gates[job] for job in MUTATION_JOBS} == {job: mutation.get(job, ()) for job in MUTATION_JOBS}
    assert "unit" in found.gates
    assert port.asked == [(suite.remote, [suite.base, suite.seed])]
    assert sum("scripts/alpha.py" in files for files in reads) == 1


@pytest.mark.feature("lab-scheduler-mutation-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize(
    "error",
    [SyntaxError("cannot parse"), subprocess.CalledProcessError(128, ["git", "worktree", "add"]), KeyError("units")],
    ids=["syntax", "checkout", "key"],
)
def test_a_plant_pull_request_head_whose_mutation_units_fail_to_build_keeps_its_test_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def failing(*args: object) -> dict[str, Any]:
        raise error

    monkeypatch.setattr(scheduler.MirrorExpander, "_mutation", failing)
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    port = fixtures.Port(fixtures.SUITE_MANIFEST)
    found = port.expander(tmp_path).expand(replace(suite.request(Priority.PULL_REQUEST), plant=True))
    assert {job: found.gates[job] for job in MUTATION_JOBS} == dict.fromkeys(MUTATION_JOBS, ())
    assert "unit" in found.gates
    assert port.asked == [(suite.remote, [suite.base, suite.seed])]


@pytest.mark.feature("lab-scheduler-mutation-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize(
    "error", [FetchPending("still fetching"), FetchUnanswered("no answer")], ids=["pending", "unanswered"]
)
def test_a_plant_pull_request_head_whose_manifest_needs_a_wait_raises_it_for_its_test_units(
    tmp_path: Path, error: Exception
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    port = Waiting(error=error)
    with pytest.raises(type(error)) as raised:
        port.expander(tmp_path).expand(replace(suite.request(Priority.PULL_REQUEST), plant=True))
    assert raised.value is error
    assert port.asked == [(suite.remote, [suite.base, suite.seed])]


@pytest.mark.feature("lab-scheduler-mutation-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize(
    "error",
    [SyntaxError("cannot parse"), subprocess.CalledProcessError(128, ["git", "worktree", "add"]), KeyError("units")],
    ids=["syntax", "checkout", "manifest"],
)
def test_a_pull_request_head_whose_mutation_units_fail_to_build_expands_its_gates_without_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def failing(root: Path, base: str, head: str) -> dict[str, list[int]]:
        raise error

    monkeypatch.setattr(scope, "changes_since", failing)
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    found = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path).expand(suite.request(Priority.PULL_REQUEST))
    assert found == scheduler.frame(Priority.PULL_REQUEST, fixtures._tree(suite, suite.head), suite.base, {})
    assert list((tmp_path / "stores").iterdir()) == [fixtures._store(tmp_path, suite)]


@pytest.mark.feature("lab-scheduler-mutation-units")
@pytest.mark.usefixtures("staticless")
def test_a_pull_request_head_with_a_test_merge_names_its_mutants_from_the_merge_against_its_first_parent(
    tmp_path: Path,
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    _git(suite.repo, "switch", "-q", "-c", "newer", suite.base)
    fixtures._commit(suite.repo, {"scripts/alpha.py": NEWER})
    _git(suite.repo, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-ff", "-m", "test", suite.head)
    merged = _git(suite.repo, "rev-parse", "HEAD").strip()
    request = replace(suite.request(Priority.PULL_REQUEST), graded_commit=merged)
    found = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path).expand(request)
    mutation = fixtures._mutation_gates(suite, merged, {"scripts/alpha.py": [9]}, TRACED, COVERED)
    assert {job: found.gates.get(job) for job in mutation} == mutation


@pytest.mark.feature("lab-scheduler-mutation-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize(
    "error",
    [None, FetchPending("still fetching"), FetchUnanswered("no answer")],
    ids=["absent", "pending", "unanswered"],
)
@pytest.mark.parametrize("tier", [Priority.HOTFIX, Priority.PULL_REQUEST])
def test_a_hotfix_or_pull_request_head_whose_manifest_needs_a_wait_expands_its_gates_without_mutation_units(
    tmp_path: Path, tier: Priority, error: Exception | None
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    found = Waiting(error=error).expander(tmp_path).expand(suite.request(tier))
    assert found == scheduler.frame(tier, fixtures._tree(suite, suite.head), suite.base, {})


@pytest.mark.feature("lab-pull-mutation-frame")
@pytest.mark.parametrize("tier", [Priority.HOTFIX, Priority.PULL_REQUEST])
def test_a_hotfix_or_pull_request_frame_requires_the_mutation_jobs_under_the_mutation_flag(tier: Priority) -> None:
    linted, stats, mutants = (unit(1),), (unit(2, "stats"),), (unit(3, "mutant"),)
    framed = scheduler.frame(tier, TREE, BASE, {"lint": linted, "mutation-stats": stats, "mutation": mutants})
    assert framed.required[-3:] == MUTATION_JOBS
    assert {job: framed.gates[job] for job in ("lint", *MUTATION_JOBS)} == {
        "lint": linted,
        "mutation-plan": (),
        "mutation-stats": stats,
        "mutation": mutants,
    }
    assert framed.flags == scheduler.Flags(mutation="true")


@pytest.mark.feature("lab-pull-mutation-frame")
@pytest.mark.parametrize(("outcome", "conclusion"), [("passed", "success"), ("failed", "failure")])
def test_a_pull_request_grade_posts_its_mutation_check_and_folds_it_into_required(
    lab: Callable[..., Run], outcome: str, conclusion: str
) -> None:
    linted, stats, mutant = unit(1), unit(2, "stats"), unit(3, "mutant")
    run = lab({HEAD_B: pull_plan({"lint": (linted,), "mutation-stats": (stats,), "mutation": (mutant,)})})
    run.push(HEAD_B, lane="pr-2", event="pull_request", action="synchronize")
    run.tick(1000)
    for grant in run.lease(slots=3):
        run.finish(grant, outcome if grant.job == scheduler.job_id(HEAD_B, mutant) else "passed", {"seconds": 1.0})
    run.tick(1100)
    assert run.lab.poster.moves(HEAD_B, "mutation")[-1] == ("completed", conclusion)
    assert run.lab.poster.moves(HEAD_B, scheduler.REQUIRED)[-1] == ("completed", conclusion)


def _admitted(lab: Callable[..., Run], hotfix: bool = False) -> tuple[Run, list[str]]:
    linted, stats, mutant, later, grouped = unit(1), unit(2, "stats"), unit(3, "mutant"), unit(4), unit(5)
    run = lab(
        {
            HEAD_A: plan({"lint": (linted,), "mutation-stats": (stats,), "mutation": (mutant,)}),
            HEAD_B: plan({"lint": (later,)}),
            HEAD_M: plan({"lint": (grouped,)}),
        }
    )
    if hotfix:
        run.lab.fixes.add("pr-1")
    run.push(HEAD_A, lane="pr-1", event="pull_request", action="synchronize")
    run.tick(1000)
    run.push(HEAD_M, lane="gh-readonly-queue/dev/pr-3", event="merge_group", action="checks_requested")
    run.push(HEAD_B, lane="pr-2", event="pull_request", action="synchronize")
    run.tick(2000)
    order = [(HEAD_A, linted), (HEAD_B, later), (HEAD_M, grouped), (HEAD_A, stats), (HEAD_A, mutant)]
    return run, [scheduler.job_id(head, item) for head, item in order]


@pytest.mark.feature("lab-pull-mutation-capacity")
@pytest.mark.parametrize("hotfix", [False, True])
def test_a_pull_request_grade_queues_its_mutation_units_behind_every_unit_of_a_merge_group_or_a_dev_push(
    lab: Callable[..., Run], hotfix: bool
) -> None:
    run, order = _admitted(lab, hotfix)
    assert run.engine.queue.pending() == order
    pushed = run.engine.queue.enqueue([unit(6), unit(7, "mutant")], "dev", {}, rank=Priority.PROMOTION)
    order[3:3] = pushed
    assert run.engine.queue.pending() == order
    linted, later, grouped = order[:3]
    leased = [linted, grouped, *pushed, later] if hotfix else [grouped, *pushed, linted, later]
    assert [job for job, _ in run.engine.queue.waiting()] == [*leased, *order[5:]]
    assert [grant.job for grant in run.lease(slots=4)] == leased[:4]


@pytest.mark.feature("lab-pull-mutation-capacity")
def test_the_first_pass_that_ends_moves_the_waiting_mutation_units_behind_dev(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, asked = lab({}), list[int]()

    def defer(wanted: Mapping[str, int]) -> list[str]:
        asked.append(len(asked))
        if len(asked) == 1:
            raise StoreSilent("nats did not answer")
        return ["old:mutant:m"]

    monkeypatch.setattr(run.engine.queue, "defer", defer)
    with pytest.raises(StoreSilent):
        run.tick(1000)
    assert run.tick(2000)[0] == "moved 1 waiting mutation units of pull requests behind dev"
    run.tick(3000)
    assert asked == [0, 1]


@pytest.mark.feature("lab-pull-mutation-capacity")
def test_a_waiting_mutation_unit_a_dev_push_needs_too_moves_into_the_class_of_dev(lab: Callable[..., Run]) -> None:
    shared, own, linted = unit(1, "mutant"), unit(2, "mutant"), unit(3)
    run = lab({HEAD_A: plan({"mutation": (shared,), "lint": (linted,)}), HEAD_B: plan({"mutation": (own,)})})
    run.push(HEAD_A, lane="dev")
    run.push(HEAD_A, lane="pr-1", event="pull_request", action="synchronize")
    run.push(HEAD_B, lane="pr-2", event="pull_request", action="synchronize")
    run.tick(1000)
    jobs = run.engine.queue
    waited = [scheduler.job_id(HEAD_A, shared), scheduler.job_id(HEAD_B, own)]
    assert jobs.retire(waited) == sorted(waited)
    for head, item in ((HEAD_A, shared), (HEAD_B, own)):
        jobs.enqueue([item], head, {}, rank=Priority.PULL_REQUEST)
    assert [job.rank for name in waited if (job := jobs.job(name))] == [Priority.PULL_REQUEST] * 2

    run.engine._deferred = False  # pyright: ignore[reportPrivateUsage]
    assert "moved 2 waiting mutation units of pull requests behind dev" in run.tick(2000)

    assert [job.rank for name in waited if (job := jobs.job(name))] == [Priority.PROMOTION, Priority.BACKFILL]
    assert jobs.pending()[-1] == waited[1]


@pytest.mark.feature("lab-pull-mutation-capacity")
def test_a_leased_mutation_unit_a_dev_push_needs_too_comes_back_in_the_class_of_dev_when_its_worker_is_lost(
    lab: Callable[..., Run],
) -> None:
    shared, own, waiting = unit(1, "mutant"), unit(2, "mutant"), unit(3)
    run = lab({HEAD_A: plan({"mutation": (shared,)}), HEAD_B: plan({"mutation": (own,)})})
    run.push(HEAD_A, lane="pr-1", event="pull_request", action="synchronize")
    run.push(HEAD_B, lane="pr-2", event="pull_request", action="synchronize")
    run.tick(1000)
    jobs = run.engine.queue
    both, alone = scheduler.job_id(HEAD_A, shared), scheduler.job_id(HEAD_B, own)
    assert {grant.job for grant in run.lease(slots=2, ttl_ms=100)} == {both, alone}
    run.push(HEAD_A, lane="dev")
    run.tick(1050)
    jobs.enqueue([waiting], HEAD_M, {}, rank=Priority.PROMOTION)
    assert jobs.pending() == [scheduler.job_id(HEAD_M, waiting)]

    assert {f"reaped {both} pending", f"reaped {alone} pending"} <= set(run.tick(1100))

    order = [both, scheduler.job_id(HEAD_M, waiting), alone]
    assert jobs.pending() == order
    assert [job.rank for name in (both, alone) if (job := jobs.job(name))] == [Priority.PROMOTION, Priority.BACKFILL]
    assert [grant.job for grant in run.lease(slots=3)] == order
    assert run.lease(slots=3) == []


@pytest.mark.feature("lab-pull-mutation-capacity")
def test_a_crashed_mutation_unit_a_dev_push_needs_too_runs_again_in_the_class_of_dev(lab: Callable[..., Run]) -> None:
    shared, waiting = unit(1, "mutant"), unit(3)
    run = lab({HEAD_A: plan({"mutation": (shared,)})})
    run.push(HEAD_A, lane="pr-1", event="pull_request", action="synchronize")
    run.tick(1000)
    [grant] = run.lease()
    run.push(HEAD_A, lane="dev")
    run.tick(1050)
    jobs = run.engine.queue
    audit, dev = unit(2), scheduler.job_id(HEAD_M, waiting)
    jobs.enqueue([waiting], HEAD_M, {}, rank=Priority.PROMOTION)
    jobs.enqueue([audit], HEAD_B, {}, rank=Priority.BACKFILL)

    run.finish(grant, "crash")
    run.tick(1100)

    assert jobs.pending() == [dev, grant.job, scheduler.job_id(HEAD_B, audit)]
    again = jobs.job(grant.job)
    assert again is not None and (again.rank, again.attempts) == (Priority.PROMOTION, 1)


@pytest.mark.feature("lab-reaped-unit-leases-next")
@pytest.mark.parametrize("dev_first", [True, False])
@pytest.mark.parametrize("crashed", [True, False])
def test_a_unit_a_dev_push_and_a_pull_request_need_comes_back_in_the_class_that_leases_first(
    lab: Callable[..., Run], dev_first: bool, crashed: bool
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    pushes: list[dict[str, str]] = [
        {"lane": "dev"},
        {"lane": "pr-1", "event": "pull_request", "action": "synchronize"},
    ]
    first, second = pushes if dev_first else pushes[::-1]
    run.push(HEAD_A, **first)
    run.tick(1000)
    [grant] = run.lease(ttl_ms=100)
    run.push(HEAD_A, **second)
    run.tick(1050)

    if crashed:
        run.finish(grant, "crash")
    run.tick(1100)

    again = run.engine.queue.job(grant.job)
    assert again is not None and (again.state, again.rank, again.attempts) == ("pending", Priority.PROMOTION, 1)


@pytest.mark.feature("lab-reaped-unit-leases-next")
def test_a_lost_unit_of_a_release_gate_keeps_its_lead_when_a_dev_push_needs_it_too(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    run.push(HEAD_A, lane="gate", event="gate")
    run.tick(1000)
    [grant] = run.lease(ttl_ms=100)
    run.push(HEAD_A, lane="dev")
    run.tick(1050)

    run.tick(1100)

    again = run.engine.queue.job(grant.job)
    assert again is not None and (again.state, again.rank, again.lag) == ("pending", Priority.PULL_REQUEST, -GATE)


@pytest.mark.feature("lab-pull-mutation-capacity")
def test_a_pull_request_grade_s_mutation_units_count_in_the_backfill_class_of_the_lab_load(
    lab: Callable[..., Run],
) -> None:
    run, _ = _admitted(lab)
    waiting = run.engine.load(2000)
    assert {name: len(estimates) for name, estimates in waiting.pending.items()} == {
        "pull_request": 2,
        "backfill": 2,
        "queue": 1,
    }
    assert "\nci_lab_slots_wanted 3.0\n" in scrape(run, 2000)
    run.lease(slots=5)
    assert run.engine.load(2000).running == {"pull_request": 2, "backfill": 2, "queue": 1}


@pytest.mark.feature("lab-pull-mutation-capacity")
@pytest.mark.parametrize("kind", ["stats", "mutant"])
@pytest.mark.parametrize(
    ("tier", "expected"),
    [(0, "backfill"), (1, "backfill"), (2, "queue"), (3, "promotion"), (4, "backfill")],
)
def test_mutation_load_class_keeps_the_queue_boundary(tier: int, kind: str, expected: str) -> None:
    assert scheduler._load_class(f"head:{kind}:key", tier) == expected


@pytest.mark.feature("lab-pull-mutation-capacity")
def test_mutation_leases_carry_the_graded_merge_commit(lab: Callable[..., Run]) -> None:
    stats, mutant = unit(2, "stats"), unit(3, "mutant")
    found = plan({"mutation-stats": (stats,), "mutation": (mutant,)})
    run = lab({HEAD_A: found})
    run.engine.ports = replace(run.engine.ports, merges=Mock(return_value=(HEAD_M, found.grader)))
    run.push(HEAD_A, lane="pr-1", event="pull_request", action="synchronize")
    held = run.lab.inbox.pending[-1]
    run.lab.inbox.pending[-1] = replace(held, event=replace(held.event, pull_number=41))
    run.tick(1000)

    assert [(grant.job, grant.graded_commit) for grant in run.lease(slots=2)] == [
        (scheduler.job_id(HEAD_A, item), HEAD_M) for item in (stats, mutant)
    ]
