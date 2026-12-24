"""Planning seats class tasks; features in the swarm, tick, hive, gates and ledger wait until weekly merges recover."""

from typing import Any

import pytest

from scripts.swarm import change_class, claim_hold, delivery_week
from scripts.swarm.naming import lane_of
from scripts.swarm_ledger import ledger_tasks

FEATURE = "swarm-feature-freeze-throughput"
AREAS = ["scripts/swarm/x.py", "scripts/tick/steps", "scripts/hive/", "./scripts/gates/a.py", "scripts/swarm_ledger"]


@pytest.fixture(autouse=True)
def fresh_verdict() -> None:
    change_class._cached.clear()


def verdict(landed: int | None, complete: bool = True) -> Any:
    from tests.store_double import StoreDouble

    store = StoreDouble()
    if landed is not None:
        delivery_week.save(store, {"week": "2026-12-07", "landings": landed, "complete": complete})
    return lambda: delivery_week.recovered(store)


@pytest.mark.feature("swarm-feature-freeze-throughput")
@pytest.mark.parametrize("path", AREAS)
def test_an_unclassed_task_in_any_of_the_five_areas_is_a_feature(path: str) -> None:
    assert change_class.classify({"territory": [path]}) == change_class.FEATURE
    assert change_class.classify({"intended_files": [path]}) == change_class.FEATURE


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_a_task_outside_the_areas_or_with_a_recorded_class_keeps_it() -> None:
    assert change_class.classify({"territory": ["scripts/install.py", "scripts/swarming.py"]}) == ""
    assert change_class.classify({"territory": AREAS[:1], "change": "fix"}) == change_class.FIX


@pytest.mark.feature("swarm-feature-freeze-throughput")
@pytest.mark.parametrize(
    ("merged", "complete", "held"),
    [(299, True, True), (300, True, True), (301, True, False), (5000, False, True), (None, True, True)],
)
def test_features_are_held_until_a_complete_week_exceeds_three_hundred(
    merged: int | None, complete: bool, held: bool
) -> None:
    recovered = change_class.recovered(verdict(merged, complete), now=0.0)
    assert change_class.held({"territory": AREAS[1:2], "claimed_by": ""}, recovered) is held


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_fixes_diagnostics_existing_claims_and_outside_work_are_never_held() -> None:
    task = {"territory": AREAS[:1], "claimed_by": ""}
    assert not change_class.held({**task, "change": "fix"}, False)
    assert not change_class.held({**task, "change": "diagnostic"}, False)
    assert not change_class.held({**task, "claimed_by": "engineer@abcdef-0001"}, False)
    assert not change_class.held({"territory": ["docs/x.md"], "claimed_by": ""}, False)


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_an_unreadable_verdict_fails_closed_and_is_cached() -> None:
    def broken() -> bool:
        raise RuntimeError("redis down")

    assert change_class.recovered(broken, now=0.0) is False
    assert change_class.recovered(verdict(400), now=10.0) is False
    assert change_class.recovered(verdict(400), now=float(change_class.VERDICT_TTL_S)) is True


@pytest.mark.parametrize(("landed", "recovered"), [(300, False), (301, True)])
def test_the_verdict_is_read_from_the_swarm_store_when_no_reader_is_given(
    monkeypatch: pytest.MonkeyPatch, landed: int, recovered: bool
) -> None:
    from scripts.swarm import store as stores
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    delivery_week.save(redis, {"week": "2026-12-07", "landings": landed, "complete": True})
    monkeypatch.setattr(stores, "connect", lambda: stores.RedisStore(redis))
    assert change_class.recovered(now=0.0) is recovered


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_a_held_feature_names_the_restriction_as_its_claim_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda read=None, now=None: False)
    task = {"id": "t1", "state": "open", "lane": "eng", "phase": "", "territory": AREAS[2:3], "claimed_by": ""}
    doc = {"phases": [], "tasks": [task]}
    assert "held until a complete week shows more than 300" in claim_hold.hold(task, {"t1": task}, doc, {}, "")
    assert claim_hold.holds(task, {"t1": task}, doc, {}, "")
    fixed = {**task, "change": "fix"}
    assert not claim_hold.holds(fixed, {"t1": fixed}, {**doc, "tasks": [fixed]}, {}, "")


@pytest.mark.feature("swarm-feature-freeze-throughput")
@pytest.mark.parametrize("by", ["master@abcdef-0001", "slave@abcdef-0001", "planner@abcdef-0001", "operator"])
def test_planning_seats_class_tasks(by: str) -> None:
    assert change_class.write_refusal({}, {"change": "feature"}, by, lane_of) == ""


@pytest.mark.feature("swarm-feature-freeze-throughput")
@pytest.mark.parametrize("by", ["engineer@abcdef-0001", "ci@abcdef-0001", "reviewer@abcdef-0001"])
def test_workers_cannot_class_a_task_or_name_its_cause(by: str) -> None:
    assert "only a master, planner or dispatcher" in change_class.write_refusal({}, {"change": "fix"}, by, lane_of)
    assert "only a master, planner or dispatcher" in change_class.write_refusal({}, {"repairs": "x"}, by, lane_of)


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_a_fix_must_name_what_it_repairs() -> None:
    by = "master@abcdef-0001"
    assert "must name the proven cause" in change_class.write_refusal({}, {"change": "fix"}, by, lane_of)
    assert change_class.write_refusal({}, {"change": "fix", "repairs": "lab hold starves"}, by, lane_of) == ""
    assert change_class.write_refusal({"change": "fix", "repairs": "x"}, {"repairs": " "}, by, lane_of)


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_a_malformed_class_is_refused() -> None:
    with pytest.raises(ValueError, match="change must be one of"):
        change_class.check({"change": "chore"})
    with pytest.raises(ValueError, match="repairs must name"):
        change_class.check({"repairs": 3})


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_the_ledger_refuses_handing_a_held_feature_to_an_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda read=None, now=None: False)
    task = {"id": "t1", "territory": AREAS[4:], "claimed_by": ""}
    refusal = ledger_tasks.class_refusal(task, {"claimed_by": "engineer@abcdef-0001"}, "engineer@abcdef-0001", {})
    assert refusal.startswith("tasks/t1 cannot be claimed")
    claimed = {**task, "claimed_by": "engineer@abcdef-0001"}
    assert ledger_tasks.class_refusal(claimed, {"state": "pr"}, "engineer@abcdef-0001", {}) == ""
    assert ledger_tasks.class_refusal({**task, "change": "fix"}, {"claimed_by": "e"}, "e", {}) == ""


@pytest.mark.feature("swarm-feature-freeze-throughput")
@pytest.mark.parametrize(
    ("task_mark", "phase_mark", "phase_done", "held"),
    [
        ({}, {}, False, True),
        ({"ordered": {"at": 5}}, {}, False, False),
        ({}, {"ordered": {"at": 5}}, False, False),
        ({}, {"ordered": {"at": 5}}, True, True),
    ],
)
def test_a_feature_the_operator_ordered_itself_or_by_its_open_phase_is_not_held(
    monkeypatch: pytest.MonkeyPatch,
    task_mark: dict[str, Any],
    phase_mark: dict[str, Any],
    phase_done: bool,
    held: bool,
) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda read=None, now=None: False)
    task = {"id": "t1", "phase": "p1", "territory": AREAS[:1], "claimed_by": "", **task_mark}
    doc = {"phases": [{"id": "p1", "done": phase_done, **phase_mark}, {"id": "p2", "ordered": {"at": 5}}]}
    assert bool(change_class.reason(task, doc)) is held
    assert bool(ledger_tasks.class_refusal(task, {"claimed_by": "e"}, "e", doc)) is held


@pytest.mark.feature("swarm-feature-freeze-throughput")
@pytest.mark.parametrize(
    ("phase", "held"), [("p-doc-replies", False), ("p-doc-22-december", False), ("p-docs", True), ("", True)]
)
def test_a_task_of_the_operators_doc_is_never_held(monkeypatch: pytest.MonkeyPatch, phase: str, held: bool) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda read=None, now=None: False)
    task = {"id": "t1", "phase": phase, "territory": AREAS[:1], "claimed_by": ""}
    doc = {"phases": [{"id": phase, "done": False}]}
    assert bool(change_class.reason(task, doc)) is held
    assert bool(ledger_tasks.class_refusal(task, {"claimed_by": "e"}, "e", doc)) is held


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_a_recorded_feature_naming_no_files_is_held_and_one_outside_the_areas_is_not() -> None:
    assert change_class.held({"change": "feature", "claimed_by": ""}, False)
    assert not change_class.held({"change": "feature", "territory": ["scripts/install.py"], "claimed_by": ""}, False)


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_a_fix_with_a_pull_request_keeps_its_class_and_check() -> None:
    by = "master@abcdef-0001"
    pending = {"change": "fix", "repairs": "x", "fresh_check": "feature-restriction", "pr_url": "u"}
    assert "keeps its class" in change_class.write_refusal(pending, {"change": "diagnostic"}, by, lane_of)
    assert "keeps its class" in change_class.write_refusal(pending, {"fresh_check": "fresh-receipt-rule"}, by, lane_of)
    waiting = {**pending, "pr_url": "", "awaiting": "fresh"}
    assert "keeps its class" in change_class.write_refusal(waiting, {"change": "feature"}, by, lane_of)
    assert change_class.write_refusal({**pending, "pr_url": ""}, {"change": "diagnostic"}, by, lane_of) == ""


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("landing", [{"pr_url": "u"}, {"awaiting": "fresh"}])
@pytest.mark.parametrize("initial", [{}, {"fresh_check": ""}])
def test_a_landed_fix_takes_its_first_check_then_keeps_it(landing: dict[str, str], initial: dict[str, str]) -> None:
    pending = {"change": "fix", "repairs": "x", **landing, **initial}
    first = {"fresh_check": "fresh-receipt-rule"}
    by = "master@abcdef-0001"
    assert "only a master, planner or dispatcher" in change_class.write_refusal(
        pending, first, "engineer@abcdef-0001", lane_of
    )
    assert change_class.write_refusal(pending, first, by, lane_of) == ""
    assigned = {**pending, **first}
    for fields in ({"fresh_check": "feature-restriction"}, {"fresh_check": ""}, {"change": "feature"}):
        assert "keeps its class" in change_class.write_refusal(assigned, fields, by, lane_of)
    assert "keeps its class" in change_class.write_refusal(pending, {"change": "feature"}, by, lane_of)


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_only_a_planning_seat_names_the_fresh_check() -> None:
    refusal = change_class.write_refusal({}, {"fresh_check": "fresh-receipt-rule"}, "engineer@abcdef-0001", lane_of)
    assert "only a master, planner or dispatcher" in refusal
    assert change_class.write_refusal({}, {"fresh_check": "fresh-receipt-rule"}, "planner@abcdef-0001", lane_of) == ""
