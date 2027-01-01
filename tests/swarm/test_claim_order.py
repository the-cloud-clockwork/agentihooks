from typing import Any

import pytest

from scripts.swarm import claim_order


def rows(*tasks):
    return {t["id"]: {"state": "open", **t} for t in tasks}


def ordered(ledger: dict[str, dict[str, Any]], fix_phase: str = "") -> list[str]:
    return [task["id"] for task in sorted(ledger.values(), key=claim_order.key(ledger, fix_phase))]


@pytest.mark.feature("swarm-claim-order")
def test_a_task_of_the_fix_phase_claims_ahead_of_every_rank() -> None:
    ledger = rows(
        {"id": "urgent", "rank": "urgent", "phase": "p1"},
        {"id": "high", "rank": "high", "phase": "p1"},
        {"id": "fix-low", "rank": "low", "phase": "fixes"},
        {"id": "fix-high", "rank": "high", "phase": "fixes"},
        {"id": "loose", "rank": "low"},
    )
    assert ordered(ledger, "fixes") == ["fix-high", "fix-low", "urgent", "high", "loose"]
    assert ordered(ledger) == ["urgent", "high", "fix-high", "fix-low", "loose"]
    assert ordered(rows({"id": "high", "rank": "high"}, {"id": "loose", "rank": "low"}), "") == ["high", "loose"]


def test_depth_is_the_longest_chain_of_open_tasks_waiting_on_each():
    ledger = rows(
        {"id": "a"},
        {"id": "b", "depends_on": ["a"]},
        {"id": "c", "depends_on": ["b"]},
        {"id": "d", "depends_on": ["a"]},
        {"id": "e", "depends_on": ["a"], "state": "done"},
        {"id": "f", "depends_on": ["missing"]},
    )
    assert claim_order.depths(ledger) == {"a": 2, "b": 1, "c": 0, "d": 0, "e": 0, "f": 0}


def test_a_dependency_cycle_ends_without_looping():
    ledger = rows({"id": "a", "depends_on": ["b"]}, {"id": "b", "depends_on": ["a"]})
    assert claim_order.depths(ledger) == {"a": 1, "b": 0}


def test_a_done_task_waits_on_nothing_and_a_null_dependency_list_counts_as_none():
    ledger = rows({"id": "a"}, {"id": "e", "depends_on": ["a"], "state": "done"}, {"id": "n", "depends_on": None})
    assert claim_order.depths(ledger) == {"a": 0, "e": 0, "n": 0}


def test_a_small_task_whose_only_dependent_is_done_keeps_its_place():
    ledger = rows(
        {"id": "first", "phase": "p1"},
        {"id": "small", "difficulty": "S", "phase": "p1"},
        {"id": "e", "depends_on": ["small"], "state": "done", "phase": "p1"},
    )
    assert ordered(ledger) == ["first", "small", "e"]


def test_a_small_task_does_not_unblock_a_dependent_that_still_waits_on_other_open_work():
    ledger = rows(
        {"id": "s", "difficulty": "S", "phase": "p1"},
        {"id": "y", "phase": "p2"},
        {"id": "d", "depends_on": ["s", "y"], "phase": "p3"},
        {"id": "big", "phase": "p1"},
        {"id": "c1", "depends_on": ["big"], "phase": "p1"},
        {"id": "c2", "depends_on": ["c1"], "phase": "p1"},
        {"id": "gone", "state": "done"},
        {"id": "s2", "difficulty": "S", "phase": "p1"},
        {"id": "d2", "depends_on": ["s2", "gone"], "phase": "p3"},
    )
    assert ordered(ledger)[:4] == ["s2", "big", "s", "y"]


def test_a_dependency_missing_from_the_ledger_still_blocks_the_dependent():
    ledger = rows(
        {"id": "big"},
        {"id": "c1", "depends_on": ["big"]},
        {"id": "c2", "depends_on": ["c1"]},
        {"id": "s", "difficulty": "S"},
        {"id": "d", "depends_on": ["s", "ghost"]},
    )
    assert ordered(ledger)[:2] == ["big", "c1"]


@pytest.mark.feature("landed-piece-order-and-stall")
@pytest.mark.parametrize(
    ("awaiting", "kind", "first"), [("fresh", "code", "s"), ("fix", "code", "big"), ("fresh", "ops", "big")]
)
def test_a_small_task_unblocks_a_dependent_whose_other_dependency_landed(awaiting: str, kind: str, first: str) -> None:
    ledger = rows(
        {"id": "big"},
        {"id": "c1", "depends_on": ["big"], "rank": "low"},
        {"id": "c2", "depends_on": ["c1"], "rank": "low"},
        {"id": "s", "difficulty": "S"},
        {"id": "d", "kind": kind, "depends_on": ["s", "landed"], "rank": "low"},
        {"id": "landed", "rank": "low", "awaiting": awaiting, "pr_url": f"https://github.com/o/r/commit/{'c' * 40}"},
    )
    assert ordered(ledger)[0] == first


@pytest.mark.feature("swarm-claim-order")
def test_key_is_rank_then_resumed_work_then_the_fast_clear_exception_then_depth() -> None:
    ledger = rows(
        {"id": "a", "rank": "high", "difficulty": "S", "phase": "p1"},
        {"id": "b", "depends_on": ["a"], "phase": "p1"},
        {"id": "c", "rank": "low", "difficulty": "M", "phase": "p2"},
    )
    key = claim_order.key(ledger, "p2")
    assert key(ledger["a"]) == (False, True, (True, (2, 1), 0), True, False, -1)
    assert key(ledger["b"]) == (False, True, (True, (2, 2), 0), True, True, 0)
    assert key(ledger["c"]) == (False, False, (True, (2, 3), 0), True, True, 0)


@pytest.mark.parametrize(
    "work",
    [
        {"branch": "engineer-a1b2c3-0001"},
        {"pr_url": "https://example.test/pull/1"},
        {"parked_on": ["gone"]},
        {"awaiting": "fix"},
    ],
)
def test_a_task_carrying_earlier_work_goes_ahead_of_fresh_tasks_of_its_rank_only(work):
    ledger = rows(
        {"id": "small", "difficulty": "S", "phase": "p1"},
        {"id": "deep"},
        {"id": "w", "depends_on": ["deep"], "rank": "low"},
        {"id": "resumed", **work},
        {"id": "urgent", "rank": "urgent"},
    )
    assert claim_order.resumed(ledger["resumed"]) and not claim_order.resumed(ledger["deep"])
    assert ordered(ledger)[:4] == ["urgent", "resumed", "small", "deep"]


@pytest.mark.parametrize("awaiting", ["", "merge", "approval"])
def test_only_a_task_awaiting_fix_counts_as_resumed_by_its_mark(awaiting):
    assert claim_order.resumed({"id": "t", "awaiting": awaiting}) is False
    assert claim_order.resumed({"id": "t", "awaiting": claim_order.FIX}) is True


def test_rank_orders_before_depth_and_the_exception():
    ledger = rows(
        {"id": "deep"},
        {"id": "w1", "depends_on": ["deep"], "rank": "low"},
        {"id": "w2", "depends_on": ["w1"], "rank": "low"},
        {"id": "small", "difficulty": "S", "rank": "low"},
        {"id": "w3", "depends_on": ["small"], "rank": "low"},
        {"id": "urgent", "rank": "urgent"},
    )
    assert ordered(ledger) == ["urgent", "deep", "small", "w1", "w2", "w3"]


@pytest.mark.feature("swarm-claim-order")
def test_within_a_rank_the_longer_chain_goes_first_and_ledger_order_breaks_ties():
    ledger = rows(
        {"id": "leaf"},
        {"id": "one"},
        {"id": "two"},
        {"id": "x", "depends_on": ["one"], "rank": "low"},
        {"id": "y", "depends_on": ["two"], "rank": "low"},
        {"id": "z", "depends_on": ["y"], "rank": "low"},
        {"id": "tie"},
    )
    assert ordered(ledger) == ["two", "one", "leaf", "tie", "y", "x", "z"]


def test_a_small_task_that_unblocks_another_goes_ahead_of_a_deeper_one():
    ledger = rows(
        {"id": "deep", "difficulty": "M"},
        {"id": "d1", "depends_on": ["deep"], "rank": "low"},
        {"id": "d2", "depends_on": ["d1"], "rank": "low"},
        {"id": "small", "difficulty": "S"},
        {"id": "s1", "depends_on": ["small"], "rank": "low"},
    )
    assert ordered(ledger)[:2] == ["small", "deep"]


def test_a_small_task_that_is_the_last_open_task_of_its_phase_goes_first():
    ledger = rows(
        {"id": "big", "phase": "p1"},
        {"id": "other", "phase": "p1"},
        {"id": "last", "difficulty": "S", "phase": "p2"},
        {"id": "closed", "phase": "p2", "state": "done"},
    )
    assert ordered(ledger) == ["last", "big", "other", "closed"]


def test_a_small_task_with_open_phase_work_and_nothing_waiting_keeps_its_place():
    ledger = rows(
        {"id": "first", "phase": "p1"},
        {"id": "small", "difficulty": "S", "phase": "p1"},
        {"id": "loose", "difficulty": "S"},
    )
    assert ordered(ledger) == ["first", "small", "loose"]


def test_a_larger_task_never_takes_the_exception():
    ledger = rows(
        {"id": "first", "phase": "p1"},
        {"id": "medium", "difficulty": "M", "phase": "p2"},
        {"id": "w", "depends_on": ["medium"], "phase": "p1", "rank": "low"},
    )
    assert ordered(ledger)[:2] == ["medium", "first"]
    ledger["medium"]["difficulty"] = "L"
    ledger["w"]["depends_on"] = []
    assert ordered(ledger)[:2] == ["first", "medium"]


def test_phase_order_is_never_used():
    ledger = rows({"id": "late", "phase": "p9"}, {"id": "early", "phase": "p1"})
    assert ordered(ledger) == ["late", "early"]
