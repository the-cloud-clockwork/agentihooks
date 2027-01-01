"""Every seam that asks whether a dependency is finished takes a piece on dev that only waits for its fresh check."""

from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import landed_task_frees_waiters
from scripts.swarm import claim_hold, fresh_proof, metrics_process, stack
from scripts.swarm_ledger import task_dependencies
from scripts.tick.steps import territory
from tests.swarm.memory_fixture import tmp_path
from tests.swarm.test_cli import env
from tests.swarm.test_done_direct_fix import held
from tests.swarm.test_name_wait import landing
from tests.swarm.test_park_landed import landed_tree
from tests.swarm.test_stack import Parked, _refused, park, parked, restack, stacked_repo
from tests.swarm.test_unmarked_fresh_proof import github
from tests.swarm_ledger.test_task_proof_page import blockers

pytestmark = pytest.mark.unit

_fixtures = env, tmp_path, parked, stacked_repo, github, landing, landed_tree
COMMIT = f"https://github.com/o/r/commit/{'c' * 40}"
WAITS = {"state": "open", "claimed_by": "", "awaiting": fresh_proof.FRESH, "pr_url": COMMIT}
AFTER_MERGE = {"contract": {"after": "yes"}}


@pytest.mark.feature("landed-task-frees-waiters")
def test_the_hold_names_only_the_dependency_that_still_holds() -> None:
    work = {"id": "work", "state": "open", "depends_on": ["landed", "other"]}
    rows = {"work": work, "landed": {"id": "landed", **WAITS}, "other": {"id": "other", "state": "open"}}
    assert claim_hold.waits(work, rows) == "it waits on task other"
    assert claim_hold.waits({**work, "kind": "ops"}, rows) == "it waits on tasks landed, other"


@pytest.mark.feature("landed-task-frees-waiters")
def test_a_task_parked_on_a_landed_piece_is_parked_no_longer() -> None:
    rows = {"landed": {"id": "landed", **WAITS}}
    assert territory._parked({"parked_on": ["landed"]}, rows) is False
    assert territory._parked({"parked_on": ["landed"], "kind": "tune"}, rows) is True


@pytest.mark.feature("landed-task-frees-waiters")
@pytest.mark.parametrize("waiter", [{}, {"kind": "ops"}, AFTER_MERGE], ids=["code", "ops", "after merge"])
@pytest.mark.parametrize("branch", [{}, {"branch": "old"}], ids=["no branch", "old branch"])
def test_a_landed_piece_is_never_a_base_to_stack_on(branch: dict[str, str], waiter: dict[str, Any]) -> None:
    rows = {"landed": {"id": "landed", **WAITS, **branch}, "open": {"id": "open", "state": "pr", "branch": "new"}}
    task = {"depends_on": ["landed", "open"], **waiter}
    assert territory._stack_base(task, rows, "repo") == [{"task": "open", "branch": "new"}]


@pytest.mark.feature("landed-task-frees-waiters")
def test_a_park_on_a_landed_piece_alone_is_refused(parked: Parked, capsys: pytest.CaptureFixture[str]) -> None:
    parked[1].rows["a"].update(WAITS)
    _refused(parked, capsys, "the task has no open dependency to park on; finish it instead")


@pytest.mark.feature("landed-task-frees-waiters")
def test_a_read_only_task_finds_no_open_dependency_in_a_landed_piece(
    parked: Parked, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = parked[1].rows
    rows["t1"].update({"kind": "research", "branch": "", "issue_url": ""})
    rows["a"].update(WAITS)
    _refused(parked, capsys, "the task waits on no open dependency; finish it, or hand it off for its window")


@pytest.mark.feature("landed-task-frees-waiters")
def test_a_tune_task_still_parks_on_a_landed_piece(parked: Parked) -> None:
    rows = parked[1].rows
    rows["t1"].update({"kind": "tune", "branch": "", "issue_url": ""})
    rows["a"].update(WAITS)
    assert park(parked[4]) == 0
    assert rows["t1"]["parked_on"] == ["a"]


@pytest.mark.feature("landed-task-frees-waiters")
def test_a_parked_task_restacks_once_its_piece_is_on_dev(
    stacked_repo: tuple[Any, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    rows = stacked_repo[1].rows
    rows["a"].update(WAITS)
    assert restack() == 0, capsys.readouterr().err
    assert rows["t1"]["parked_on"] == []


@pytest.mark.feature("landed-task-frees-waiters")
def test_a_landing_without_a_check_name_waits_for_it_behind_a_landed_piece(
    parked: Parked, landing: tuple[Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    rows = parked[1]
    rows.rows["a"].update(WAITS)
    rows.rows["t1"]["depends_on"] = ["a"]
    capsys.readouterr()
    assert park(parked[4]) == 0, capsys.readouterr().err
    assert held(rows) == ("open", "", fresh_proof.FRESH, landing[1])


@pytest.mark.feature("landed-task-frees-waiters")
def test_the_page_shows_a_waiter_of_a_landed_piece_as_free() -> None:
    piece = {"id": "t1", "title": "Build the inbox", **WAITS}
    waiter = {"id": "t2", "title": "Deliver messages", "state": "open", "depends_on": ["t1"]}
    reopened = [{**piece, "pr_url": ""}, {**piece, "awaiting": "fix"}, {**piece, "proof": {"refuted": "no"}}]
    proving = [{**waiter, "kind": "tune"}, {**waiter, "kind": "ops"}, {**waiter, **AFTER_MERGE}]
    assert blockers([piece, waiter])[1] == ""
    assert blockers([piece, {**waiter, "depends_on": [], "parked_on": ["t1"]}])[1] == ""
    assert blockers([{**piece, "state": "pr", "branch": "old"}, waiter])[1] == ""
    for row in reopened:
        assert blockers([row, waiter])[1] == "Waiting until Build the inbox is done"
    for row in proving:
        assert blockers([piece, row])[1] == "Waiting until Build the inbox is done"
        assert blockers([{**piece, "state": "pr", "branch": "old"}, row])[1] == "Waiting until Build the inbox is done"


@pytest.mark.feature("landed-task-frees-waiters")
def test_the_metrics_worker_reads_a_proof_after_the_merge() -> None:
    work = {"id": "work", "state": "open", "depends_on": ["landed"], **AFTER_MERGE}
    rows = {row["id"]: metrics_process._task(row) for row in (work, {"id": "landed", **WAITS})}
    assert task_dependencies.ready(rows["work"], rows) is False


@pytest.mark.feature("landed-task-frees-waiters")
def test_the_registered_check_passes_on_the_installed_ledger() -> None:
    assert fresh_proof.CHECKS["landed-task-frees-waiters"] is landed_task_frees_waiters.freed
    assert landed_task_frees_waiters.freed() is True


@pytest.mark.feature("landed-task-frees-waiters")
@pytest.mark.parametrize("answer", [True, False])
def test_the_check_fails_once_every_piece_is_judged_alike(answer: bool) -> None:
    def alike(dependency: dict[str, Any], task: dict[str, Any]) -> bool:
        return answer

    module: ModuleType = task_dependencies
    with patch.object(module, "finished", alike):
        assert landed_task_frees_waiters.freed() is False


@pytest.mark.feature("landed-task-frees-waiters")
def test_the_park_rule_reads_the_shared_rule() -> None:
    row = {"id": "t1", "depends_on": ["a"], **AFTER_MERGE}
    assert stack._open_dependencies(row, {"a": {"id": "a", **WAITS}}) == [{"id": "a", **WAITS}]
