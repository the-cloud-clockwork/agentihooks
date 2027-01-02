"""The master loop digest lists, from one pass snapshot, the focus records whose tasks are all claimed, in a pull
request or done, the open urgent tasks, the blockers of every focused open pull request, the green unqueued pull
requests of focused or urgent tasks and the pull request tasks whose owner is gone."""

import json
from typing import Any

import pytest

from scripts.hive import join_report
from scripts.inbox.outbox import stable_id
from scripts.swarm import master_loop, ready, stall_watch
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import AgentRecord
from scripts.tick.adapters.fakes import FakeInbox
from scripts.tick.deadline import Deadline

pytestmark = pytest.mark.unit

SLUG = "sw"
MINUTE = 60_000
NOW = 1_800_000_000_000
LIVE = frozenset({"engineer@one", "engineer@two", "engineer@three"})
PLANS = [{"id": "a", "title": "Swarm"}]
PHASES = [{"id": f"p{n}", "title": f"Phase {n}", "plan": "plans/a"} for n in (1, 2, 3)]


def url(task_id: str) -> str:
    return f"https://github.com/o/r/pull/{task_id[1:]}"


def task(task_id: str, phase: str, state: str = "open", **fields: Any) -> dict[str, Any]:
    return {"id": task_id, "lane": "eng", "state": state, "phase": phase, **fields}


def held(task_id: str, phase: str, owner: str, state: str = "pr", **fields: Any) -> dict[str, Any]:
    return task(task_id, phase, state, claimed_by=owner, pr_url=url(task_id), **fields)


def focus(target: str, verb: str = "focus") -> dict[str, Any]:
    return {"id": f"{verb}-{target}", "verb": verb, "target": target, "by": "operator", "at": 1, "reason": ""}


def pull(**fields: Any) -> PullRequest:
    return PullRequest(**{"state": "OPEN", "merged_at": None, "pushed_at": None, "red": False, **fields})


GREEN = pull(resolved=True)
TASKS = [
    held("t1", "p1", "engineer@one", depends_on=["t4"]),
    held("t2", "p1", "engineer@two", state="claimed", rank="urgent"),
    task("t3", "p1", "done"),
    task("t4", "p2", lane="ci"),
    held("t5", "p2", "engineer@gone"),
    task("t6", "p3", rank="urgent"),
    held("t7", "p3", "engineer@three", rank="urgent"),
    task("t8", "p3", "done", rank="urgent"),
    held("t9", "p3", "engineer@four", rank="urgent"),
    held("t10", "p3", "engineer@hive", rank="urgent"),
    held("t11", "p3", "engineer@left", rank="urgent", awaiting=ready.AWAITING),
    held("t12", "p3", "engineer@stale", state="claimed"),
    task("t13", "p3", "done"),
    held("t14", "p3", "engineer@three", rank="urgent"),
    held("t15", "p3", "engineer@three", rank="urgent"),
]
PULLS: dict[str, PullRequest | None] = {
    url("t1"): pull(draft=True, mergeable="CONFLICTING", red=True, resolved=True, failed=("tests",)),
    url("t2"): GREEN,
    url("t7"): GREEN,
    url("t9"): pull(resolved=True, queued=True),
    url("t10"): pull(resolved=True, draft=True),
    url("t11"): GREEN,
    url("t12"): pull(red=True, resolved=True, failed=("lint",)),
    url("t14"): pull(resolved=True, unpassed_gate="semgrep"),
    url("t15"): pull(resolved=True, merge_problem="behind dev"),
}
HIVE = AgentRecord("engineer@hive", "eng", "t10", hive="hive-one", execution_id="x1", generation=1)
AGENTS = [
    AgentRecord("engineer@four", "eng", "t9", started_at=NOW - 5 * MINUTE),
    AgentRecord("engineer@stale", "eng", "t12", started_at=NOW - 60 * MINUTE),
    HIVE,
]


def ledger(*records: dict[str, Any], tasks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"plans": PLANS, "phases": PHASES, "tasks": TASKS if tasks is None else tasks, "freezes": list(records)}


SEEDED = ledger(focus("phases/p1"), focus("phases/p2"), focus("lane:review"), focus("tasks/t13", "freeze"))


def heartbeats(beat_at: int) -> dict[tuple[str, str], str]:
    report = {"agent": HIVE.name, "execution_id": HIVE.execution_id, "status": "running"}
    row = {**report, "generation": HIVE.generation, "heartbeat_at": beat_at}
    return {(join_report.key("hive-one"), HIVE.execution_id): json.dumps(row)}


def snapshot(
    doc: dict[str, Any] = SEEDED, pulls: dict[str, PullRequest | None] = PULLS, beat_at: int = NOW
) -> master_loop.Snapshot:
    reports = heartbeats(beat_at)
    return master_loop.Snapshot(
        doc, pulls, AGENTS, LIVE, lambda name, key: reports.get((name, key)), NOW, lambda name: None
    )


@pytest.mark.feature("master-loop-seat-inbox")
def test_one_seeded_snapshot_fills_all_five_sections_in_a_stable_order() -> None:
    found = master_loop.digest(snapshot())
    assert found.focus == (master_loop.Focus("phases/p1", (("t1", "pr"), ("t2", "claimed"), ("t3", "done"))),)
    assert found.urgent == (
        master_loop.Urgent("t10", "pr", "engineer@hive"),
        master_loop.Urgent("t11", "pr", "engineer@left"),
        master_loop.Urgent("t14", "pr", "engineer@three"),
        master_loop.Urgent("t15", "pr", "engineer@three"),
        master_loop.Urgent("t2", "claimed", "engineer@two"),
        master_loop.Urgent("t6", "open", ""),
        master_loop.Urgent("t7", "pr", "engineer@three"),
        master_loop.Urgent("t9", "pr", "engineer@four"),
    )
    assert found.pulls == (
        master_loop.Pull(
            "t1",
            url("t1"),
            (
                "draft",
                "merge conflict",
                "failed required checks: tests",
                "not queued",
                "not released for merge",
                "waits on t4",
            ),
        ),
        master_loop.Pull("t2", url("t2"), ("not queued", "not released for merge", "no open dependency")),
        master_loop.Pull("t5", url("t5"), (master_loop.UNKNOWN,)),
    )
    assert found.green == (master_loop.Green("t2", url("t2")), master_loop.Green("t7", url("t7")))
    assert found.gone == (
        master_loop.Gone("t12", url("t12"), "engineer@stale"),
        master_loop.Gone("t5", url("t5"), "engineer@gone"),
    )


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_focus_with_an_open_member_or_no_member_is_not_ready() -> None:
    mixed = ledger(focus("phases/p2"))
    empty = ledger(focus("lane:review"))
    assert master_loop.digest(snapshot(mixed)).focus == ()
    assert master_loop.digest(snapshot(empty)).focus == ()


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_lane_selector_focus_uses_the_focus_membership_resolver() -> None:
    rows = [task("t1", "p1", "pr", lane="review"), task("t2", "p2", "done", lane="review"), task("t3", "p1")]
    found = master_loop.digest(snapshot(ledger(focus("lane:review"), tasks=rows), {}))
    assert found.focus == (master_loop.Focus("lane:review", (("t1", "pr"), ("t2", "done"))),)


@pytest.mark.feature("master-loop-seat-inbox")
def test_without_a_focus_record_no_task_counts_as_focused() -> None:
    found = master_loop.digest(snapshot(ledger()))
    assert (found.focus, found.pulls) == ((), ())
    assert found.green == (
        master_loop.Green("t2", url("t2")),
        master_loop.Green("t7", url("t7")),
    )


@pytest.mark.feature("master-loop-seat-inbox")
def test_an_unavailable_pull_view_is_unknown_and_never_green() -> None:
    nothing: dict[str, PullRequest | None] = {url("t2"): None}
    found = master_loop.digest(snapshot(pulls=nothing))
    assert [(row.task, row.blockers) for row in found.pulls] == [
        ("t1", (master_loop.UNKNOWN,)),
        ("t2", (master_loop.UNKNOWN,)),
        ("t5", (master_loop.UNKNOWN,)),
    ]
    assert found.green == ()


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_merged_focused_pull_request_leaves_the_blocker_list() -> None:
    merged = {**PULLS, url("t2"): pull(state="MERGED", resolved=True)}
    assert [row.task for row in master_loop.digest(snapshot(pulls=merged)).pulls] == ["t1", "t5"]


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_stale_hive_heartbeat_marks_its_owner_gone() -> None:
    found = master_loop.digest(snapshot(beat_at=NOW - 2 * join_report.HEARTBEAT_MS - 1))
    assert [row.task for row in found.gone] == ["t10", "t12", "t5"]


@pytest.mark.feature("master-loop-seat-inbox")
@pytest.mark.parametrize("ended", [True, False], ids=["ended", "missing"])
def test_a_gone_owner_without_an_open_report_keeps_the_digest_read_only(ended: bool) -> None:
    baseline = master_loop.digest(snapshot())
    report = {
        "agent": HIVE.name,
        "execution_id": HIVE.execution_id,
        "generation": HIVE.generation,
        "status": "ended",
        "heartbeat_at": NOW,
    }
    key = join_report.ended_key("hive-one", HIVE.execution_id)
    reports = {key: json.dumps(report)} if ended else {}
    before = reports.copy()
    reads: list[str] = []

    def get(name: str) -> str | None:
        reads.append(name)
        return reports.get(name)

    snap = master_loop.Snapshot(SEEDED, PULLS, AGENTS, LIVE, lambda name, execution: None, NOW, get)
    found = master_loop.digest(snap)
    assert (found.focus, found.urgent, found.pulls, found.green) == (
        baseline.focus,
        baseline.urgent,
        baseline.pulls,
        baseline.green,
    )
    assert [row.task for row in found.gone] == ["t10", "t12", "t5"]
    assert reads == [key]
    assert reports == before


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_task_without_a_state_reads_as_open() -> None:
    rows = [{"id": "t1", "lane": "eng", "phase": "p1", "rank": "urgent"}]
    assert master_loop.digest(snapshot(ledger(tasks=rows), {})).urgent == (master_loop.Urgent("t1", "open", ""),)


@pytest.mark.feature("master-loop-seat-inbox")
def test_an_ownerless_pull_request_task_is_gone_and_a_closed_one_is_not() -> None:
    rows = [
        task("t1", "p1", "pr", pr_url=url("t1")),
        held("t2", "p1", "engineer@gone"),
        held("t3", "p1", "engineer@gone", state="claimed"),
    ]
    pulls: dict[str, PullRequest | None] = {
        url("t1"): GREEN,
        url("t2"): pull(state="MERGED", resolved=True),
        url("t3"): pull(state="CLOSED"),
    }
    found = master_loop.digest(snapshot(ledger(tasks=rows), pulls))
    assert found.gone == (master_loop.Gone("t1", url("t1"), ""),)


@pytest.mark.feature("master-loop-seat-inbox")
def test_an_owner_record_counts_only_on_its_own_task_and_the_grace_ends_at_its_limit() -> None:
    grace = stall_watch.limits().owner * MINUTE
    rows = [held("t1", "p1", "engineer@moved"), held("t2", "p1", "engineer@edge")]
    agents = [
        AgentRecord("engineer@moved", "eng", "t9", started_at=NOW),
        AgentRecord("engineer@edge", "eng", "t2", started_at=NOW - grace),
    ]
    snap = master_loop.Snapshot(ledger(tasks=rows), {}, agents, LIVE, lambda name, key: None, NOW, lambda name: None)
    assert [row.task for row in master_loop.digest(snap).gone] == ["t1", "t2"]


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_blockers_name_every_check_the_queue_the_release_and_each_open_dependency() -> None:
    rows = {"d1": task("d1", "p1"), "d2": task("d2", "p1", "done")}
    waiting = held("t1", "p1", "engineer@one", depends_on=["d1", "d2", "d3"])
    released = held("t2", "p1", "engineer@one", awaiting=ready.AWAITING)
    red = pull(
        red=True, failed=("lint", "tests"), required_pending=True, merge_problem="behind dev", unpassed_gate="semgrep"
    )
    assert master_loop.blockers(waiting, red, rows) == (
        "failed required checks: lint, tests",
        "required checks running",
        "merge problem: behind dev",
        "gate not passed: semgrep",
        "not queued",
        "not released for merge",
        "waits on d1, d3",
    )
    assert master_loop.blockers(released, pull(red=True, running=True, queued=True), {}) == (
        "failed required checks",
        "required checks running",
        "queued",
        "released for merge",
        "no open dependency",
    )
    assert master_loop.blockers(released, pull(), {}) == (
        "required checks unresolved",
        "not queued",
        "released for merge",
        "no open dependency",
    )


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_item_text_names_only_filled_sections_and_says_none_without_any() -> None:
    header = master_loop.HEADER.format(slug=SLUG)
    empty = master_loop.text(SLUG, master_loop.Digest((), (), (), (), ()))
    assert empty.splitlines() == [header, "New or changed since the last message:", f"- {master_loop.NONE}"]
    body = master_loop.text(SLUG, master_loop.digest(snapshot(ledger())))
    heads = [line for line in body.splitlines() if line[:1].isdigit()]
    assert heads == [f"{n}. {master_loop.SECTIONS[n - 1]}:" for n in (2, 4, 5)]
    assert f"- t7 {url('t7')}" in body.splitlines()


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_item_text_lists_every_new_row_of_every_section() -> None:
    found = master_loop.Digest(
        (master_loop.Focus("phases/p1", (("t1", "pr"), ("t2", "done"))),),
        (master_loop.Urgent("t3", "open", ""),),
        (master_loop.Pull("t1", url("t1"), ("draft", "not queued")),),
        (master_loop.Green("t4", url("t4")),),
        (master_loop.Gone("t5", url("t5"), ""),),
    )
    assert master_loop.text(SLUG, found).splitlines() == [
        f"Master loop duties for swarm {SLUG}, computed by the tick from this pass. Evidence only: nothing was changed.",
        "New or changed since the last message:",
        f"1. {master_loop.SECTIONS[0]}:",
        "- phases/p1: t1 pr, 1 done",
        f"2. {master_loop.SECTIONS[1]}:",
        "- t3 open, owner none",
        f"3. {master_loop.SECTIONS[2]}:",
        f"- t1 {url('t1')}: draft; not queued",
        f"4. {master_loop.SECTIONS[3]}:",
        f"- t4 {url('t4')}",
        f"5. {master_loop.SECTIONS[4]}:",
        f"- t5 {url('t5')}, owner none",
    ]


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_item_identity_is_fixed_per_swarm_and_window() -> None:
    first = (master_loop.item_id(SLUG, None), master_loop.ref(SLUG, None))
    assert first == (master_loop.item_id(SLUG, None), master_loop.ref(SLUG, None))
    assert first == (stable_id("master loop", SLUG, ""), f"{SLUG}:master-loop:first")
    assert master_loop.item_id(SLUG, "5") != first[0]
    assert master_loop.ref(SLUG, "5") == f"{SLUG}:master-loop:5"
    assert master_loop.item_id("other", None) != first[0]


@pytest.mark.feature("master-loop-seat-inbox")
def test_an_inbox_answer_that_is_no_item_keeps_the_window_open() -> None:
    held = master_loop.item_id(SLUG, None)
    assert master_loop.deliver(FakeInbox(), Deadline.after(5), SLUG, None, "duties") == (
        False,
        f"message {held} holds another item; the master loop window stays open",
        "",
    )


@pytest.mark.feature("master-loop-seat-inbox")
@pytest.mark.parametrize(
    ("last", "now", "expected"),
    [
        (None, NOW, True),
        (str(NOW), NOW + master_loop.WINDOW_MS - 1, False),
        (str(NOW), NOW + master_loop.WINDOW_MS, True),
    ],
)
def test_a_window_is_due_first_and_then_every_twenty_minutes(last: str | None, now: int, expected: bool) -> None:
    assert master_loop.WINDOW_MS == 1_200_000
    assert master_loop.due(last, now) is expected
