"""An ordered focus holds open work only in the swarm lanes where it covers open work, for every reader of the hold."""

from typing import Any

import pytest

from scripts.feature_checks import swarm_lane_focus_scope
from scripts.swarm import (
    blockers,
    claim_hold,
    dispatcher,
    focus_push,
    focused_urgent,
    freeze,
    fresh_proof,
    swarm_lanes,
)
from scripts.swarm.health import focus_check, stall_blockers
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_stats
from scripts.swarm_ledger.repository import hierarchy
from tests.swarm import test_stall_blockers as stalls
from tests.swarm.test_freeze import record, task

store = stalls.store
pytestmark = pytest.mark.unit

PLANS = [{"id": "a", "title": "Lab"}, {"id": "b", "title": "Rest"}]
PHASES: list[dict[str, Any]] = [
    {"id": "one", "title": "Lab work", "plan": "plans/a"},
    {"id": "rest", "title": "Rest", "plan": "plans/b"},
    {"id": "two", "title": "Page", "plan": "plans/b", "swarm_lane": 2},
    {"id": "three", "title": "Docs", "plan": "plans/b", "swarm_lane": 3},
]
ROWS = [
    task("hot", phase="one"),
    task("cold", phase="rest"),
    task("page", phase="two"),
    task("style", phase="two"),
    task("guide", phase="three"),
]


def ledger(*targets: str, rows: list[dict[str, Any]] | None = None, **fields: Any) -> dict[str, Any]:
    tasks = [dict(row) for row in (ROWS if rows is None else rows)]
    freezes = [{**record(target), **fields} for target in targets]
    return {"plans": PLANS, "phases": PHASES, "slices": [], "tasks": tasks, "freezes": freezes}


def held(doc: dict[str, Any]) -> set[str]:
    """The open tasks the focus holds, asked of the gate and of both claim hold answers, which have to agree."""
    graph: dict[str, Any] = hierarchy.project(doc)[0]
    queue = freeze.admitted(doc, graph)
    rows = {row["id"]: row for row in doc["tasks"]}
    waiting = [row for row in doc["tasks"] if row["state"] == "open"]
    gated = {row["id"] for row in waiting if freeze.claim_gate(row, doc, graph, "")}
    assert {row["id"] for row in waiting if claim_hold.holds(row, rows, doc, graph, "", queue)} == gated
    named = {row["id"]: claim_hold.hold(row, rows, doc, graph, "") for row in waiting}
    assert named == {row["id"]: claim_hold.FOCUS if row["id"] in gated else "" for row in waiting}
    return gated


@pytest.mark.parametrize("target", ["phases/one", "tasks/hot", "plans/a"])
@pytest.mark.feature("swarm-lane-focus-scope")
def test_with_every_task_in_lane_1_a_focus_holds_all_other_work(target: str) -> None:
    rows = [{**row, "phase": "one" if row["id"] == "hot" else "rest"} for row in ROWS]
    assert held(ledger(target, rows=rows)) == {"cold", "page", "style", "guide"}


@pytest.mark.parametrize(
    ("targets", "waiting"),
    [
        (["phases/one"], {"cold"}),
        (["tasks/page"], {"style"}),
        (["phases/three"], set()),
        (["phases/one", "tasks/page"], {"cold", "style"}),
        (["phases/one", "phases/two"], {"cold"}),
    ],
)
@pytest.mark.feature("swarm-lane-focus-scope")
def test_a_focus_holds_only_the_lanes_where_it_covers_open_work(targets: list[str], waiting: set[str]) -> None:
    assert held(ledger(*targets)) == waiting


@pytest.mark.feature("swarm-lane-focus-scope")
def test_one_focus_whose_tasks_sit_in_two_lanes_holds_both() -> None:
    rows = [*ROWS, task("lab-page", phase="one", swarm_lane=2)]
    assert held(ledger("phases/one", rows=rows)) == {"cold", "page", "style"}


@pytest.mark.parametrize("end", [{"state": "done"}, {"out_of_scope": True}])
@pytest.mark.feature("swarm-lane-focus-scope")
def test_a_lane_whose_focused_work_ended_holds_nothing(end: dict[str, Any]) -> None:
    rows = [{**row, **end} if row["id"] == "hot" else row for row in ROWS]
    assert held(ledger("phases/one", "tasks/page", rows=rows)) - {"hot"} == {"style"}


@pytest.mark.feature("swarm-lane-focus-scope")
def test_a_focus_without_the_operators_hand_or_words_holds_no_lane() -> None:
    assert held(ledger("phases/one", by="master")) == set()


@pytest.mark.feature("swarm-lane-focus-scope")
def test_a_lane_1_task_that_lane_2_work_waits_on_is_free_under_a_lane_1_focus() -> None:
    rows = [*ROWS, task("base", phase="rest"), task("top", phase="two", state="blocked", depends_on=["base"])]
    assert held(ledger("phases/one", rows=rows)) == {"cold"}


@pytest.mark.feature("swarm-lane-focus-scope")
def test_a_task_the_ledger_view_does_not_hold_stays_held() -> None:
    doc, ghost = ledger("phases/one"), task("ghost")
    assert freeze.claim_gate(ghost, doc, hierarchy.project(doc)[0], "")
    assert freeze.notice(doc, [ghost], "") == (
        "The swarm has no task it may start: 1 open task is held by the focus on phase Lab work"
    )


@pytest.mark.feature("swarm-lane-focus-scope")
def test_get_focus_reads_claimable_for_the_free_lane() -> None:
    found = focus_check.read(ledger("phases/one"), "focus/plans/b", "", 0)
    assert isinstance(found, dict)
    assert {row["id"]: row["verdict"] for row in found["tasks"]} == {
        "cold": claim_hold.FOCUS,
        "page": focus_check.CLAIMABLE,
        "style": focus_check.CLAIMABLE,
        "guide": focus_check.CLAIMABLE,
    }


@pytest.mark.feature("swarm-lane-focus-scope")
def test_the_time_left_leaves_out_only_the_tasks_of_the_held_lane() -> None:
    doc = ledger("phases/one")
    assert ledger_stats.frozen(doc, {row["id"]: row for row in doc["tasks"]}, {}) == {"cold"}


@pytest.mark.feature("swarm-lane-focus-scope")
def test_the_drained_notice_names_only_the_focus_that_holds_the_waiting_lane() -> None:
    doc = ledger("phases/one", "tasks/page")
    rows = {row["id"]: row for row in doc["tasks"]}
    head = "The swarm has no task it may start"
    assert freeze.notice(doc, [rows["cold"]], "") == f"{head}: 1 open task is held by the focus on phase Lab work"
    assert freeze.notice(doc, [rows["style"]], "") == f"{head}: 1 open task is held by the focus on task page"
    assert freeze.notice(doc, [rows["cold"], rows["style"]], "") == (
        f"{head}: 2 open tasks are held by the focus on phase Lab work and the focus on task page"
    )
    assert freeze.notice(doc, [rows["guide"]], "") == freeze.DRAINED


@pytest.mark.feature("swarm-lane-focus-scope")
def test_the_page_marks_no_row_whose_work_runs_in_a_free_lane() -> None:
    doc = ledger("phases/one")
    marked = freeze.marks(doc, hierarchy.project(doc)[0], "", False)
    assert set(marked["held"]) == {"phases/rest", "tasks/cold"}


@pytest.mark.feature("swarm-lane-focus-scope")
def test_the_focused_ids_sent_to_the_seats_leave_out_the_free_lanes() -> None:
    assert focus_push.ids(ledger("phases/one")) == ["hot"]


@pytest.mark.feature("swarm-lane-focus-scope")
def test_an_urgent_task_in_a_free_lane_counts_as_inside_the_focus() -> None:
    doc = ledger("phases/one")
    assert {row["id"] for row in doc["tasks"] if focused_urgent.focused(doc, row["id"])} == {
        "hot",
        "page",
        "style",
        "guide",
    }


@pytest.mark.parametrize(("name", "found"), [("cold", []), ("page", [stall_blockers.MERGE_STALL])])
@pytest.mark.feature("swarm-lane-focus-scope")
def test_a_pull_request_of_a_free_lane_counts_for_the_merge_stall(
    store: RedisStore, name: str, found: list[str]
) -> None:
    store.update(stalls.SLUG, gates={"stall-blockers": "enforce"})
    now = stalls._now(store)
    stalls._merged(store, now - 2 * stalls.HOUR)
    rows = [{**row, "state": "pr", "pr_url": "pr-a"} if row["id"] == name else row for row in ROWS]
    doc = ledger("phases/one", rows=rows)
    github = stalls._pulls(**{"pr-a": stalls._open()})
    stall_blockers.observe(store, stalls.SLUG, doc, doc["tasks"], github, now, stalls._never)
    assert list(blockers.active(store, stalls.SLUG, now)) == found


@pytest.mark.feature("swarm-lane-focus-scope")
def test_the_rank_worker_copy_reads_the_lanes_the_whole_ledger_reads() -> None:
    rows = [
        task("ended", phase="rest", state="done", swarm_lane=3),
        task("hot", phase="one", depends_on=["ended"]),
        task("cold", phase="rest", depends_on=["ended"]),
        task("page", phase="two", depends_on=["ended"]),
        task("read", phase="rest", kind="review", description="Read it. Author task ended.", depends_on=["ended"]),
    ]
    doc = ledger("phases/one", rows=rows)
    config = SwarmConfig("sw", "/repo", max_eng=1, max_ci=1)
    found = dispatcher.Gathered("sw", config, doc, 1, None, None, {}, frozenset())
    copied = dispatcher.rank_payload(found).doc
    assert dispatcher.guarded(doc, "") == {"hot", "page", "read"}
    assert dispatcher.guarded(copied, "") == {"hot", "page", "read"}


@pytest.mark.parametrize(
    ("broken", "stand_in"),
    [
        ("", None),
        ("one lane for every task", lambda doc: {row["id"]: 1 for row in doc["tasks"]}),
        ("a lane of its own for every task", lambda doc: {row["id"]: at for at, row in enumerate(doc["tasks"])}),
    ],
)
@pytest.mark.feature("swarm-lane-focus-scope")
def test_the_registered_check_passes_and_fails_once_the_hold_ignores_the_lanes(
    monkeypatch: pytest.MonkeyPatch, broken: str, stand_in: Any
) -> None:
    assert fresh_proof.CHECKS["swarm-lane-focus-scope"] is swarm_lane_focus_scope.scoped
    if broken:
        monkeypatch.setattr(swarm_lanes, "work_lanes", stand_in)
    assert swarm_lane_focus_scope.scoped() is (broken == "")
