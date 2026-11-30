"""An ordinary pull request or hotfix head grades the test units its change selects.

The lab selects tests by the contract the Actions select step uses: recorded coverage, the tests that import a changed
module, changed and added test modules, and the harness and documentation rules. A selected scope runs the manifest
batches holding a selected test file and one unit per selected test module the manifest lists no test of, under the
unit-selected job with the manifest commit; documentation alone expands no test and reads no manifest; a change the
contract sends to the full suite frames the full scope's jobs with no lab test unit. Selected test units fold the
required check and take only the slots left free after every waiting unit.
"""

import json
from collections.abc import Callable, Collection
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import expand_tests, scheduler
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Priority, Unit
from scripts.ci_lab.webhooks import HeadEvent
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_scheduler import lab as lab
from tests.ci_lab.test_scheduler import staticless as staticless

TIERS = [Priority.PULL_REQUEST, Priority.HOTFIX]
SELECTED = scheduler.SCOPED["selected"][0]
ALPHA_TESTS = "tests/test_alpha.py"
BETA_TESTS = "tests/test_beta.py"
DOCS_TESTS = "tests/test_docs.py"
EDITED_BETA = "def test_second():\n    assert True\n"
EDITED_ALPHA = fixtures.ALPHA.replace("return 2", "return 7")
UNRECORDED: dict[str, Any] = {"units": [], "files": [], "escapes": False}
ALPHA_ONLY: dict[str, Any] = {
    **fixtures.SUITE_MANIFEST,
    "tests": {**fixtures.SUITE_MANIFEST["tests"], fixtures.SECOND_TEST: UNRECORDED},
}
NOTHING_RECORDED: dict[str, Any] = {
    **fixtures.SUITE_MANIFEST,
    "tests": dict.fromkeys(fixtures.SUITE_MANIFEST["tests"], UNRECORDED),
}


def _change(suite: fixtures.Suite, files: dict[str, str], *dropped: str) -> str:
    fixtures._git(suite.repo, "switch", "-q", "-c", "change", suite.base)
    if dropped:
        fixtures._git(suite.repo, "rm", "-q", *dropped)
    return fixtures._commit(suite.repo, files)


def _units(suite: fixtures.Suite, head: str, manifest: dict[str, Any], files: Collection[str]) -> tuple[Unit, ...]:
    contents = fixtures._contents(suite, head)
    blobs = {path: fixtures._blob(suite.repo, head, path) for path in contents}
    chain = Toolchain("3.12", {}, blobs[fixtures.LOCK], blobs["pyproject.toml"], "image", {})
    every = expand_tests.units(manifest, contents, blobs, json.loads(contents[scheduler.DURATIONS]), chain)
    listed = tuple(unit for unit in every if any(test.partition("::")[0] in files for test in unit.members))
    return listed + expand_tests.unlisted_units(manifest, contents, files, chain)


def _selected(tier: Priority, suite: fixtures.Suite, head: str, units: tuple[Unit, ...]) -> scheduler.Plan:
    framed = scheduler.frame(tier, fixtures._tree(suite, head), suite.base, {SELECTED: units}, scope="selected")
    return replace(framed, manifest="dev")


def _members(plan: scheduler.Plan) -> list[tuple[str, ...]]:
    return [unit.members for unit in plan.gates[SELECTED]]


def _plan(gates: dict[str, tuple[Unit, ...]], authoritative: tuple[str, ...] = ()) -> scheduler.Plan:
    return scheduler.frame(Priority.PULL_REQUEST, fixtures.TREE, fixtures.BASE, gates, authoritative, scope="selected")


def _test(number: int) -> Unit:
    return fixtures.unit(number, expand_tests.KIND)


def _pull(run: fixtures.Run, tier: Priority = Priority.PULL_REQUEST, lane: str = "feature") -> None:
    _arrive(run, fixtures.HEAD_A, fixtures.REPO, fixtures.BASE, tier, lane)


def _arrive(run: fixtures.Run, head: str, repo: str, base: str, tier: Priority, lane: str) -> None:
    if tier == Priority.HOTFIX:
        run.lab.fixes.add(lane)
    event = HeadEvent("pull_request", repo, head, base, fixtures.ACTOR, "synchronize")
    run.lab.inbox.pending.append(scheduler.Head(event, lane))


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
def test_an_ordinary_head_grades_the_batches_of_the_tests_its_source_change_reaches(
    tmp_path: Path, tier: Priority
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    head = _change(suite, {"scripts/alpha.py": EDITED_ALPHA})
    port = fixtures.Port(ALPHA_ONLY)
    found = port.expander(tmp_path).expand(suite.request(tier, head))
    assert _members(found) == [(fixtures.FIRST_TEST,), (fixtures.OTHER_TEST,)]
    assert found == _selected(tier, suite, head, _units(suite, head, ALPHA_ONLY, {ALPHA_TESTS}))
    assert port.asked == [(suite.remote, [suite.base, suite.seed])]
    assert port.looked == []


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
def test_an_ordinary_head_also_grades_the_tests_whose_recorded_run_executed_its_change(
    tmp_path: Path, tier: Priority
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    head = _change(suite, {"scripts/alpha.py": EDITED_ALPHA})
    found = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path).expand(suite.request(tier, head))
    assert _members(found) == [(fixtures.FIRST_TEST,), (fixtures.OTHER_TEST,), (fixtures.SECOND_TEST,)]
    assert found == _selected(
        tier, suite, head, _units(suite, head, fixtures.SUITE_MANIFEST, {ALPHA_TESTS, BETA_TESTS})
    )


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
def test_an_ordinary_head_grades_the_tests_that_import_the_module_it_changes(tmp_path: Path, tier: Priority) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    importing = _change(
        suite, {BETA_TESTS: "import scripts.alpha\n\n\ndef test_second():\n    assert scripts.alpha.second()\n"}
    )
    head = fixtures._commit(suite.repo, {"scripts/alpha.py": EDITED_ALPHA})
    port = fixtures.Port(NOTHING_RECORDED)
    found = port.expander(tmp_path).expand(replace(suite.request(tier, head), base=importing))
    assert _members(found) == [(fixtures.FIRST_TEST,), (fixtures.OTHER_TEST,), (fixtures.SECOND_TEST,)]
    assert port.asked == [(suite.remote, [importing, suite.base, suite.seed])]


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
def test_an_ordinary_head_grades_the_batches_of_a_test_module_it_edits(tmp_path: Path, tier: Priority) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    head = _change(suite, {BETA_TESTS: EDITED_BETA})
    found = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path).expand(suite.request(tier, head))
    assert _members(found) == [(fixtures.SECOND_TEST,)]
    assert found == _selected(tier, suite, head, _units(suite, head, fixtures.SUITE_MANIFEST, {BETA_TESTS}))


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
def test_an_ordinary_head_grades_one_unit_for_a_test_module_it_adds_that_the_manifest_lacks(
    tmp_path: Path, tier: Priority
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    head = _change(suite, {fixtures.GAMMA: "def test_third():\n    pass\n"})
    found = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path).expand(suite.request(tier, head))
    assert _members(found) == [(fixtures.GAMMA,)]
    assert found == _selected(tier, suite, head, _units(suite, head, fixtures.SUITE_MANIFEST, {fixtures.GAMMA}))


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
def test_an_ordinary_head_grades_no_unit_for_a_test_module_it_deletes(tmp_path: Path, tier: Priority) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    head = _change(suite, {BETA_TESTS: EDITED_BETA}, ALPHA_TESTS)
    found = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path).expand(suite.request(tier, head))
    assert _members(found) == [(fixtures.SECOND_TEST,)]


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
def test_a_documentation_only_ordinary_head_grades_no_test_and_reads_no_manifest(
    tmp_path: Path, tier: Priority
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    head = _change(suite, {"docs/c.md": "e\n"})
    port = fixtures.Port()
    found = port.expander(tmp_path).expand(suite.request(tier, head))
    assert found == scheduler.frame(tier, fixtures._tree(suite, head), suite.base, {})
    assert (port.asked, port.looked) == ([], [])


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
def test_a_documentation_change_a_markdown_test_reads_grades_that_test_and_reads_the_manifest_once(
    tmp_path: Path, tier: Priority
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    reading = _change(
        suite, {DOCS_TESTS: "from pathlib import Path\n\n\ndef test_docs():\n    Path('docs').glob('*.md')\n"}
    )
    head = fixtures._commit(suite.repo, {"docs/c.md": "e\n"})
    port = fixtures.Port(fixtures.SUITE_MANIFEST)
    found = port.expander(tmp_path).expand(replace(suite.request(tier, head), base=reading))
    assert _members(found) == [(DOCS_TESTS,)]
    assert found.manifest == "dev"
    assert port.asked == [(suite.remote, [reading, suite.base, suite.seed])]


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
@pytest.mark.parametrize(("changed", "read"), [("tests/conftest.py", False), ("scripts/unread.py", True)])
def test_an_ordinary_head_the_contract_sends_to_the_full_suite_frames_its_jobs_with_no_lab_test_unit(
    tmp_path: Path, tier: Priority, changed: str, read: bool
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    head = _change(suite, {changed: "import os\n"})
    port = fixtures.Port(fixtures.SUITE_MANIFEST)
    found = port.expander(tmp_path).expand(suite.request(tier, head))
    assert found == scheduler.frame(tier, fixtures._tree(suite, head), suite.base, {}, scope="full")
    assert found.required == (*scheduler.PULL_REQUIRED, *scheduler.SCOPED["full"])
    assert port.asked == ([(suite.remote, [suite.base, suite.seed])] if read else [])


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
def test_an_ordinary_head_whose_change_needs_recorded_coverage_cannot_expand_without_a_manifest(
    tmp_path: Path, tier: Priority
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    head = _change(suite, {"scripts/alpha.py": EDITED_ALPHA})
    with pytest.raises(ValueError, match=f"^no dependency manifest at or before {suite.base}$"):
        fixtures.Port().expander(tmp_path).expand(suite.request(tier, head))


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
def test_an_ordinary_head_graded_on_its_test_merge_selects_from_the_merge_s_first_parent(
    tmp_path: Path, tier: Priority
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    head = _change(suite, {BETA_TESTS: EDITED_BETA})
    fixtures._git(suite.repo, "switch", "-q", "--detach", suite.head)
    fixtures._git(suite.repo, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-ff", "-m", "m", head)
    merge = fixtures._git(suite.repo, "rev-parse", "HEAD").strip()
    request = replace(suite.request(tier, head), graded_commit=merge)
    found = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path).expand(request)
    assert _members(found) == [(fixtures.SECOND_TEST,)]
    units = _units(suite, merge, fixtures.SUITE_MANIFEST, {BETA_TESTS})
    assert found == replace(_selected(tier, suite, merge, units), merge_base=suite.head, graded_commit=merge)


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.parametrize("tier", TIERS)
def test_a_selected_frame_keeps_its_test_units_under_the_selected_job(tier: Priority) -> None:
    batch = (_test(1),)
    found = scheduler.frame(
        tier, fixtures.TREE, fixtures.BASE, {SELECTED: batch, "unit": (_test(2),)}, scope="selected"
    )
    assert found.gates == {**dict.fromkeys(scheduler.PULL_REQUIRED, ()), SELECTED: batch}
    assert found.outputs == {"select": {"scope": "selected"}}
    assert found.required == (*scheduler.PULL_REQUIRED, SELECTED)


@pytest.mark.feature("lab-scheduler-test-units")
def test_a_plant_frame_stays_a_full_scope_run_whatever_scope_it_is_given() -> None:
    gates = {"unit": (_test(1),)}
    found = scheduler.frame(Priority.PULL_REQUEST, fixtures.TREE, fixtures.BASE, gates, plant=True, scope="selected")
    assert found == scheduler.frame(Priority.PULL_REQUEST, fixtures.TREE, fixtures.BASE, gates, plant=True)
    assert found.outputs == {"select": {"scope": "full"}}


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.parametrize("passed", [True, False])
def test_a_selected_test_unit_the_store_answers_posts_its_check_and_folds_the_required_check(
    lab: Callable[..., fixtures.Run], passed: bool
) -> None:
    linted, tested = fixtures.unit(1), _test(2)
    run = lab({fixtures.HEAD_A: _plan({"lint": (linted,), SELECTED: (tested,)})})
    run.cache(linted)
    run.cache(tested, passed=passed)
    _pull(run)
    run.tick(1000)
    conclusion = "success" if passed else "failure"
    assert run.grade(fixtures.HEAD_A).conclusion == conclusion
    assert run.lab.poster.moves(fixtures.HEAD_A, SELECTED) == [("completed", conclusion)]
    assert run.lab.poster.moves(fixtures.HEAD_A, scheduler.REQUIRED) == [("completed", conclusion)]


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.parametrize("outcome", ["passed", "failed"])
def test_a_selected_test_unit_a_worker_runs_folds_the_required_check_by_its_outcome(
    lab: Callable[..., fixtures.Run], outcome: str
) -> None:
    tested = _test(2)
    run = lab({fixtures.HEAD_A: _plan({SELECTED: (tested,)})})
    run.engine.queue.offer("worker", 1, 1000)
    _pull(run)
    run.tick(1000)
    [grant] = run.lease()
    assert grant.job == scheduler.job_id(fixtures.HEAD_A, tested)
    run.finish(grant, outcome, {"seconds": 1.0})
    run.tick(1100)
    conclusion = "success" if outcome == "passed" else "failure"
    assert run.grade(fixtures.HEAD_A).conclusion == conclusion
    assert run.lab.poster.moves(fixtures.HEAD_A, SELECTED)[-1] == ("completed", conclusion)
    assert run.lab.poster.moves(fixtures.HEAD_A, scheduler.REQUIRED)[-1] == ("completed", conclusion)


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.parametrize("tier", TIERS)
def test_selected_test_units_take_only_the_slots_left_free_after_every_waiting_unit(
    lab: Callable[..., fixtures.Run], tier: Priority
) -> None:
    linted, first, second, later = fixtures.unit(1), _test(2), _test(3), fixtures.unit(4)
    run = lab(
        {
            fixtures.HEAD_A: _plan({"lint": (linted,), SELECTED: (first, second)}),
            fixtures.HEAD_B: fixtures.pull_plan({"lint": (later,)}),
        }
    )
    run.engine.queue.offer("worker", 2, 1000)
    _pull(run, tier, "pr-1")
    run.tick(1000)
    queued = [scheduler.job_id(fixtures.HEAD_A, item) for item in (linted, first)]
    assert run.engine.queue.pending() == queued
    assert [slot.held for slot in run.grade(fixtures.HEAD_A).units.values()] == [False, False, True]
    _arrive(run, fixtures.HEAD_B, fixtures.REPO, fixtures.BASE, tier, "pr-2")
    run.tick(1100)
    assert run.engine.queue.pending() == [*queued, scheduler.job_id(fixtures.HEAD_B, later)]
    assert run.grade(fixtures.HEAD_A).units[fixtures.ref(second)].held


@pytest.mark.feature("lab-scheduler-test-units")
def test_a_shed_backfill_class_holds_the_selected_test_units_and_still_enqueues_the_static_units(
    lab: Callable[..., fixtures.Run],
) -> None:
    linted, tested = fixtures.unit(1), _test(2)
    run = lab({fixtures.HEAD_A: _plan({"lint": (linted,), SELECTED: (tested,)})}, spend=fixtures.LOW_BUDGET)
    fixtures._spend(run)
    run.engine.queue.offer("worker", 8, 1000)
    _pull(run)
    run.tick(1000)
    assert run.engine.queue.pending() == [scheduler.job_id(fixtures.HEAD_A, linted)]
    assert run.grade(fixtures.HEAD_A).units[fixtures.ref(tested)].held


@pytest.mark.feature("lab-scheduler-test-units")
def test_a_restarted_scheduler_grades_a_selected_grade_to_its_end_without_expanding_it_again(
    lab: Callable[..., fixtures.Run],
) -> None:
    tested = _test(2)
    run = lab({fixtures.HEAD_A: _plan({SELECTED: (tested,)})})
    _pull(run)
    run.tick(1000)
    restarted = fixtures.Run(run.lab, run.lab.build(0, Policy(), None))
    restarted.engine.queue.offer("worker", 1, 2000)
    restarted.tick(2000)
    [grant] = restarted.lease()
    restarted.finish(grant, "passed", {"seconds": 1.0})
    restarted.tick(2100)
    grade = restarted.grade(fixtures.HEAD_A)
    assert (scheduler._scope(grade), grade.conclusion) == ("selected", "success")
    assert grade.required == [*scheduler.PULL_REQUIRED, SELECTED]
    assert len(run.lab.expander.seen) == 1
    assert run.lab.poster.moves(fixtures.HEAD_A, SELECTED)[-1] == ("completed", "success")


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.parametrize("authoritative", [(), (SELECTED,)], ids=["shadow", "listed"])
def test_a_selected_test_check_posts_as_its_lab_check_only_when_the_base_lists_it(
    lab: Callable[..., fixtures.Run], authoritative: tuple[str, ...]
) -> None:
    tested = _test(2)
    run = lab({fixtures.HEAD_A: _plan({SELECTED: (tested,)}, authoritative)})
    run.cache(tested)
    _pull(run)
    run.tick(1000)
    assert [post[5] for post in run.lab.poster.posts if post[1] == SELECTED] == [not authoritative]
    assert run.grade(fixtures.HEAD_A).idle == []


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", TIERS)
@pytest.mark.parametrize("passed", [True, False])
def test_an_ordinary_head_posts_the_verdict_of_the_test_its_change_selects_in_its_required_check(
    tmp_path: Path, lab: Callable[..., fixtures.Run], tier: Priority, passed: bool
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    head = _change(suite, {BETA_TESTS: EDITED_BETA})
    run = lab({})
    run.engine.ports = replace(run.engine.ports, expander=fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path))
    [tested] = _units(suite, head, fixtures.SUITE_MANIFEST, {BETA_TESTS})
    run.cache(tested, passed=passed)
    _arrive(run, head, suite.remote, suite.base, tier, "change")
    run.tick(1000)
    conclusion = "success" if passed else "failure"
    assert run.lab.poster.moves(head, SELECTED) == [("completed", conclusion)]
    assert run.lab.poster.moves(head, scheduler.REQUIRED) == [("completed", conclusion)]
