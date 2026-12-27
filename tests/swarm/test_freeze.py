import sys
from types import FrameType
from typing import Any

import pytest

from scripts.doctor import loop, priming
from scripts.swarm import capacity, freeze, readiness
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm.tick import tick
from scripts.swarm_ledger.repository import hierarchy
from tests.helpers.seat import seat_owner, view
from tests.swarm.test_tick import FakeLedger, FakeRuntime, workers

pytestmark = pytest.mark.unit

PLANS = [{"id": "a", "title": "Swarm v2"}, {"id": "b", "title": "Ledger polish"}]
PHASES = [
    {"id": "p1", "title": "Build", "plan": "plans/a"},
    {"id": "p2", "title": "Ship", "plan": "plans/b"},
]
SLICES = [{"id": "a.first", "phase": "phases/p1"}]


def record(target: str, verb: str = "focus") -> dict[str, Any]:
    return {"id": f"{verb}-{target}", "verb": verb, "target": target, "by": "operator", "at": 1, "reason": ""}


def doc(*freezes, tasks=()):
    return {"plans": PLANS, "phases": PHASES, "slices": SLICES, "tasks": list(tasks), "freezes": list(freezes)}


def task(task_id="t1", **fields):
    return {"id": task_id, "lane": "eng", "state": "open", "phase": "p1", **fields}


ELSEWHERE = {"id": "t9", "lane": "ci", "state": "open", "phase": "p2", "kind": "research"}


def held(row, *freezes, fix_phase="", tasks=()):
    found = doc(*freezes, tasks=[row, *tasks])
    return freeze.held(row, found, hierarchy.project(found)[0], fix_phase)


def test_no_freezes_hold_nothing():
    assert not held(task())
    assert not freeze.held(task(), {"tasks": []}, {}, "")


@pytest.mark.parametrize("target", ["plans/b", "phases/p2", "lane:ci", "kind:research"])
@pytest.mark.feature("swarm-focus")
def test_a_focus_elsewhere_holds_a_normal_task(target):
    assert held(task(), record(target, "focus"), tasks=[ELSEWHERE])


@pytest.mark.parametrize("target", ["plans/a", "phases/p1", "slices/a.first", "tasks/t1", "lane:eng", "kind:code"])
def test_a_task_inside_any_focus_is_free(target):
    row = task(slice="slices/a.first")
    assert not held(row, record("plans/b", "focus"), record(target, "focus"))


@pytest.mark.feature("swarm-focus")
def test_only_a_doctor_fix_passes_a_focus_and_an_urgent_task_waits_for_it():
    assert held(task(rank="urgent"), record("plans/b", "focus"), tasks=[ELSEWHERE])
    assert not held(task(phase=loop.FIX_PHASE), record("lane:ci", "focus"), fix_phase=loop.FIX_PHASE, tasks=[ELSEWHERE])
    assert held(task(phase=loop.FIX_PHASE), record("lane:ci", "focus"), tasks=[ELSEWHERE])
    assert held(task(phase=loop.FIX_PHASE), record("lane:ci", "focus"), fix_phase="p7", tasks=[ELSEWHERE])
    assert held(task(rank="high"), record("plans/b", "focus"), tasks=[ELSEWHERE])


@pytest.mark.parametrize("state", ["claimed", "pr", "blocked", "done"])
def test_claimed_pull_request_and_blocked_work_is_never_held(state):
    assert not held(task(state=state), record("plans/b", "focus"), tasks=[ELSEWHERE])


@pytest.mark.parametrize("target", ["plans/b", "phases/p2", "lane:ci", "kind:research"])
def test_claim_gate_holds_an_unfocused_task_only_while_the_focus_has_open_work(target):
    row = task()
    found = doc(record(target, "focus"), tasks=[row, ELSEWHERE])
    assert freeze.claim_gate(row, found, hierarchy.project(found)[0], "")
    finished = doc(record(target, "focus"), tasks=[row, {**ELSEWHERE, "state": "done"}])
    assert not freeze.claim_gate(row, finished, hierarchy.project(finished)[0], "")


def test_claim_gate_still_holds_a_watched_task() -> None:
    row = task()
    plain_doc = doc(tasks=[row])
    assert not freeze.claim_gate(row, plain_doc, hierarchy.project(plain_doc)[0], "")
    watched_doc = {**doc(tasks=[row]), freeze.WATCHED: ["the focus elsewhere"]}
    assert freeze.claim_gate(row, watched_doc, hierarchy.project(watched_doc)[0], "")


@pytest.mark.parametrize("target", ["tasks/t2", "phases/p1", "lane:eng"])
@pytest.mark.feature("swarm-focus-plan-work")
def test_a_plan_task_of_a_phase_holding_focused_work_passes_the_focus(target: str) -> None:
    plan = task("plan-p1", lane="plan", kind="plan")
    assert held(plan, record("tasks/t9", "focus"), tasks=[ELSEWHERE])
    assert not held(plan, record(target, "focus"), tasks=[task("t2"), ELSEWHERE])


@pytest.mark.feature("swarm-focus-plan-work")
def test_a_focus_still_holds_the_work_beside_the_plan_work_it_admits() -> None:
    focus, focused = record("tasks/t2", "focus"), task("t2")
    plan = task("plan-p1", lane="plan", kind="plan", depends_on=["t9"])
    assert held(task("t4"), focus, tasks=[focused])
    assert held(task("t7", kind="plan"), focus, tasks=[focused])
    assert held(task("plan-p2", lane="plan", kind="plan", phase="p2"), focus, tasks=[focused])
    assert held(ELSEWHERE, focus, tasks=[focused, plan])
    phaseless = {"id": "plan-x", "lane": "plan", "state": "open"}
    assert held(phaseless, record("tasks/t6", "focus"), tasks=[{"id": "t6", "lane": "eng", "state": "open"}])
    admits = doc(focus, tasks=[focused, plan])
    assert freeze.admitted(admits, hierarchy.project(admits)[0]) == {"t2", "plan-p1"}


def test_a_cycle_in_the_parent_links_ends_the_walk() -> None:
    row = task()
    graph = {
        "tasks/t1": ("task", "phases/p1", 0),
        "phases/p1": ("phase", "plans/a", 0),
        "plans/a": ("plan", "phases/p1", 0),
    }
    assert freeze.ancestry(row, graph) == ["tasks/t1", "phases/p1", "plans/a"]


def test_the_walk_climbs_to_the_root_and_stops_at_the_chain_bound():
    found = doc(tasks=[task(slice="slices/a.first")])
    assert freeze.ancestry(found["tasks"][0], hierarchy.project(found)[0]) == [
        "tasks/t1",
        "slices/a.first",
        "phases/p1",
        "plans/a",
    ]
    assert freeze.ancestry({"id": "t1"}, {}) == ["tasks/t1"]
    graph = {f"phases/n{i}": ("phase", f"phases/n{i + 1}", 0) for i in range(1, 80)}
    chain = freeze.ancestry(task(phase="n1"), graph)
    assert len(chain) == hierarchy.CHAIN
    assert chain[-1] == f"phases/n{hierarchy.CHAIN - 1}"


@pytest.mark.feature("swarm-focus")
def test_each_focus_target_is_named_in_plain_words() -> None:
    named = {
        "plans/a": "plan Swarm v2",
        "phases/p2": "phase Ship",
        "slices/a.first": "slice a.first",
        "tasks/t9": "task Wire the page",
        "tasks/t8": "task t8",
        "lane:ci": "the ci lane",
        "kind:research": "research tasks",
    }
    found = doc(tasks=[task("t9", title="Wire the page")])
    assert {target: freeze._named(found, target) for target in named} == named


@pytest.mark.feature("swarm-focus")
def test_selector_values_and_node_ids_keep_every_later_separator() -> None:
    assert freeze.covers("lane:x:y", {"lane": "x:y"}, [])
    assert freeze.covers("tasks/a:b", {"id": "a:b"}, ["tasks/a:b"])
    assert not freeze.covers("lane:", {}, [])
    row = task()
    found = doc(
        record("lane:x:y"), record("tasks/x/y"), record("groups/g1"), tasks=[row, task("t2", phase="p2", lane="x:y")]
    )
    assert freeze.unfocused(row, found, hierarchy.project(found)[0], "")
    assert freeze._named(found, "lane:x:y") == "the x:y lane"
    assert freeze._named(found, "tasks/x/y") == "task x/y"
    assert freeze._named(found, "groups/g1") == "groups g1"


def test_only_a_doctor_swarm_has_a_fix_phase():
    assert freeze.fix_phase(SwarmConfig("sw", "/repo", max_eng=1, max_ci=1)) == ""
    assert (
        freeze.fix_phase(SwarmConfig("sw", "/repo", max_eng=1, max_ci=1, template=priming.TEMPLATE)) == loop.FIX_PHASE
    )


def test_the_drain_notice_counts_held_work_and_names_only_the_ordered_focuses_holding_it() -> None:
    elsewhere = task("t2", phase="p2")
    one = doc(record("plans/b", "focus"), tasks=[task(), elsewhere])
    assert freeze.notice(one, one["tasks"], "") == (
        "The swarm has no task it may start: 1 open task is held by the focus on plan Ledger polish"
    )
    rows = [task(), task("t5"), elsewhere, task("t3", out_of_scope=True), task("t4", state="claimed", lane="ci")]
    two = doc(record("plans/b", "focus"), record("lane:ci", "focus"), tasks=rows)
    assert freeze.notice(two, rows, "") == (
        "The swarm has no task it may start: 2 open tasks are held by the focus on plan Ledger polish "
        "and the focus on the ci lane"
    )
    assert freeze.notice(doc(record("plans/b"), tasks=[task()]), [task()], "") == freeze.DRAINED
    unordered = {**record("plans/b", "focus"), "by": "master"}
    assert freeze.notice(doc(unordered, tasks=[task(), elsewhere]), [task()], "") == freeze.DRAINED
    quoted = {**unordered, "quote": "plans/b first"}
    assert freeze.notice(doc(quoted, tasks=[task(), elsewhere]), [task()], "") == (
        "The swarm has no task it may start: 1 open task is held by the focus on plan Ledger polish"
    )


def test_the_drain_notice_names_a_lane_focus_holding_work() -> None:
    row, ci = task(), task("t2", lane="ci")
    assert freeze.notice(doc(record("lane:ci", "focus"), tasks=[row, ci]), [row], "") == (
        "The swarm has no task it may start: 1 open task is held by the focus on the ci lane"
    )


class FrozenLedger(FakeLedger):
    def __init__(self, tasks, *freezes):
        super().__init__(tasks)
        self.phases, self.freezes = [dict(p) for p in PHASES], list(freezes)

    def state(self, slug):
        return {**super().state(slug), "plans": PLANS, "slices": SLICES, "freezes": self.freezes}


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    s = RedisStore(StoreDouble())
    s.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    return s


def spawned(runtime):
    return [task_id for _, _, task_id in runtime.spawned]


def launch(store: RedisStore, ledger: FakeLedger, runtime: FakeRuntime, now_ms: int) -> list[str]:
    """One pass of swarm ``sw`` at ``now_ms`` on the events path: the tick runs, then each task the readiness offers
    name is seated through hub admission in offer order while its lane holds fewer agents than the swarm's lane cap,
    each listed in ``runtime``'s spawned launches as the removed tick launch listed it."""
    actions = tick("sw", store, ledger, runtime, now_ms=now_ms)
    config = store.config("sw")
    caps = {"eng": config.max_eng, "ci": config.max_ci}
    for offer in readiness.offers(view(store, ledger, "sw"), now_ms):
        lane = offer.data["lane"]
        if sum(1 for agent in workers(store) if agent.lane == lane and agent.state != "finished") < caps.get(lane, 0):
            agent = seat_owner(store, ledger, runtime, offer.key, now_ms)
            runtime.spawned.append((lane, agent.name, offer.key))
    return actions


def test_a_focused_plan_without_open_work_leaves_an_urgent_task_and_a_normal_one_claimable(store):
    ledger = FrozenLedger(
        [{"id": "normal", "phase": "p2"}, {"id": "urgent", "phase": "p2", "rank": "urgent"}],
        record("plans/a", "focus"),
    )
    runtime = FakeRuntime()
    launch(store, ledger, runtime, now_ms=1_000)
    assert spawned(runtime) == ["urgent", "normal"]
    assert ledger.rows["normal"]["state"] != "open"


@pytest.mark.feature("swarm-focus")
def test_a_claimed_task_outside_a_new_focus_keeps_its_agent(store: RedisStore) -> None:
    ledger = FrozenLedger([{"id": "t1", "phase": "p1"}, {"id": "t2", "phase": "p2", "state": "blocked"}])
    runtime = FakeRuntime()
    launch(store, ledger, runtime, now_ms=1_000)
    agent = workers(store)[0]
    ledger.freezes = [record("phases/p2")]
    launch(store, ledger, runtime, now_ms=2_000)
    assert runtime.killed == []
    assert [a.name for a in workers(store)] == [agent.name]
    assert ledger.rows["t1"]["claimed_by"] == agent.name
    ledger.rows["t1"]["state"] = "pr"
    launch(store, ledger, runtime, now_ms=3_000)
    assert runtime.killed == [] and ledger.rows["t1"]["state"] == "pr"
    ledger.rows["t1"]["state"] = "done"
    launch(store, ledger, runtime, now_ms=4_000)
    assert spawned(runtime) == ["t1"] and ledger.rows["t1"]["state"] == "done"


def test_a_doctor_swarm_claims_its_fix_task_under_a_focus(store):
    store.update("sw", template=priming.TEMPLATE)
    ledger = FrozenLedger(
        [
            {"id": "fix", "phase": loop.FIX_PHASE},
            {"id": "watch", "phase": "p1"},
            {"id": "focused", "phase": "p2", "lane": "ci", "state": "blocked"},
        ],
        record("lane:ci", "focus"),
    )
    _, ready = capacity.ready_work("sw", store, ledger.state("sw"))
    assert [t["id"] for t in ready["eng"]] == ["fix"]


def test_an_unfocused_task_waits_for_the_focused_one(store: RedisStore) -> None:
    ledger = FrozenLedger(
        [{"id": "cold", "phase": "p2"}, {"id": "hot", "phase": "p1"}, {"id": "plain", "phase": "p1"}],
        record("tasks/hot", "focus"),
    )
    _, ready = capacity.ready_work("sw", store, ledger.state("sw"))
    assert {t["id"] for t in ready["eng"]} == {"hot"}


def test_a_doctor_drain_counts_no_fix_task_as_held(store):
    store.update("sw", template=priming.TEMPLATE)
    ledger = FrozenLedger(
        [
            {"id": "cause", "phase": loop.FIX_PHASE, "state": "blocked"},
            {"id": "fix", "phase": loop.FIX_PHASE, "depends_on": ["cause"]},
        ],
        record("lane:ci", "focus"),
    )
    tick("sw", store, ledger, FakeRuntime(), now_ms=1_000)
    assert store.config("sw").state == "drained"
    assert ledger.notes == ["The swarm has no task left to start, one blocked task waits for you"]


def test_a_drain_with_nothing_held_keeps_the_plain_notice(store):
    ledger = FrozenLedger([{"id": "t1", "phase": "p1", "state": "done"}], record("plans/b"))
    tick("sw", store, ledger, FakeRuntime(), now_ms=1_000)
    assert ledger.notes == ["The swarm has no task left to start"]


@pytest.mark.feature("ledger-stats-admission-batch")
def test_held_accepts_a_precomputed_admitted_queue_and_skips_recomputing_it(monkeypatch):
    row, elsewhere = task(phase="p1"), ELSEWHERE
    found = doc(record("lane:ci", "focus"), tasks=[row, elsewhere])
    graph = hierarchy.project(found)[0]
    precomputed = freeze.admitted(found, graph)
    calls: list[int] = []
    original = freeze.admitted

    def counting(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(freeze, "admitted", counting)
    with_queue = freeze.held(row, found, graph, "", precomputed)
    assert calls == []
    without_queue = freeze.held(row, found, graph, "")
    assert calls == [1]
    assert with_queue == without_queue is True


@pytest.mark.feature("ledger-page-marks-admission-once")
@pytest.mark.parametrize("open_tasks", [2, 40])
def test_marks_derives_the_admitted_queue_once_whatever_the_open_task_count(
    open_tasks: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        task(f"t{index}", phase=f"p{index % 2 + 1}", lane="eng" if index % 3 else "ci") for index in range(open_tasks)
    ]
    found = doc(record("lane:ci", "focus"), tasks=rows)
    graph = hierarchy.project(found)[0]
    calls: list[int] = []
    original = freeze.admitted

    def counting(ledger: dict[str, Any], nodes: dict[str, Any]) -> frozenset[str] | None:
        calls.append(1)
        return original(ledger, nodes)

    monkeypatch.setattr(freeze, "admitted", counting)
    marked = freeze.marks(found, graph, "", False)
    assert sorted(marked["held"]) == sorted(f"tasks/t{index}" for index in range(open_tasks) if index % 3)
    assert set(marked) == {"held"}
    assert calls == [1]


@pytest.mark.feature("ledger-page-marks-lookup")
@pytest.mark.parametrize(
    ("target", "held_nodes"),
    [
        ("tasks/t1", {"plans/b", "phases/p2", "tasks/t9"}),
        ("slices/a.first", {"plans/b", "phases/p2", "tasks/t9"}),
        ("phases/p1", {"plans/b", "phases/p2", "tasks/t9"}),
        ("plans/a", {"plans/b", "phases/p2", "tasks/t9"}),
        ("lane:eng", {"tasks/t9"}),
    ],
)
def test_marks_leave_free_every_node_above_and_below_a_focus(target: str, held_nodes: set[str]) -> None:
    found = doc(record(target), tasks=[task(slice="slices/a.first"), {**ELSEWHERE, "swarm_lane": 1}])
    assert set(freeze.marks(found, hierarchy.project(found)[0], "", False)["held"]) == held_nodes


@pytest.mark.feature("ledger-page-marks-lookup")
def test_marks_do_not_compare_each_node_with_each_focus() -> None:
    phases = [{"id": f"x{index}", "title": "x", "plan": "plans/b"} for index in range(200)]

    def calls(freezes: int) -> int:
        found = doc(record("tasks/t1"), *[record(f"tasks/gone{index}") for index in range(freezes)], tasks=[task()])
        found["phases"] = [*PHASES, *phases]
        graph, counted = hierarchy.project(found)[0], [0]

        def count(frame: FrameType, event: str, _: object) -> None:
            counted[0] += event == "call" and frame.f_code.co_filename == freeze.__file__

        sys.setprofile(count)
        try:
            held_nodes = freeze.marks(found, graph, "", False)["held"]
        finally:
            sys.setprofile(None)
        assert set(held_nodes) == {"plans/b", "phases/p2", "slices/a.first", *(f"phases/{row['id']}" for row in phases)}
        return counted[0]

    assert calls(40) - calls(20) < len(phases)


@pytest.mark.feature("ready-ordered-offer-first")
def test_waits_names_what_each_task_of_the_ledger_waits_on() -> None:
    phases: list[dict[str, Any]] = [{"id": "p1"}, {"id": "p2", "depends_on": ["p1"]}]
    rows: list[dict[str, Any]] = [task("t1"), task("t2", phase="p2", depends_on=["t9"], parked_on=["t8"])]
    waits_on = freeze.waits({"phases": phases, "tasks": rows})
    assert [waits_on(row) for row in rows] == [[], ["t9", "t8", "t1"]]
    assert freeze.waits({})(rows[1]) == ["t9", "t8"]


@pytest.mark.feature("ready-ordered-offer-first")
def test_reached_walks_from_every_seed_along_the_links_and_stops_at_cold_work() -> None:
    rows: dict[str, dict[str, Any]] = {
        "a": task("a", depends_on=["b"]),
        "b": task("b", depends_on=["c", "a"]),
        "c": task("c"),
        "d": task("d", depends_on=["c"]),
    }

    def links(row: dict[str, Any]) -> list[str]:
        return row.get("depends_on") or []

    assert freeze.reached(["a"], rows, set(), links) == {"a", "b", "c"}
    assert freeze.reached(["a", "d"], rows, {"b"}, links) == {"a", "d", "c"}
    assert freeze.reached([], rows, set(), links) == set()
    assert freeze.reached(["gone"], rows, set(), links) == {"gone"}
