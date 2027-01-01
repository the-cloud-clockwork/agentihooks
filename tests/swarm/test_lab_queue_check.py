"""The registered checks of the kept lab queue and of the load figures made from it fail once the lab reads the whole
queue again or trusts a lost connection."""

from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast
from unittest.mock import patch

import pytest

from scripts.ci_lab import (
    merged_retirement,
    named_heads,
    old_grades,
    queue,
    ref_listing,
    retired_checks,
    scheduler,
    stale_heads,
)
from scripts.feature_checks import (
    lab_branch_heads,
    lab_enqueue_reads,
    lab_newer_push,
    lab_old_grades,
    lab_quiet_grades,
    lab_retired_checks,
    lab_shared_listing,
    lab_start_branches,
)
from scripts.inbox import record_store
from scripts.inbox.record_client import StoreClient
from scripts.swarm import fresh_proof


@pytest.mark.feature("lab-queue-reads-changes")
def test_the_kept_queue_check_fails_once_an_ask_reads_everything_or_a_lost_connection_reads_little() -> None:
    check = fresh_proof.CHECKS["lab-queue-reads-changes"]
    assert check()
    with patch.object(record_store, "KEPT_READS", ("lrange", "hgetall")):
        assert not check()
    with patch.object(record_store.Copies, "older", return_value=None):
        assert not check()
    with patch.object(StoreClient, "cuts", return_value=0):
        assert not check()


def _every_record(jobs: queue.Queue) -> dict[str, int]:
    return {job: slots for job, (slots, _) in jobs.slots(jobs.pending()).items()}


@pytest.mark.feature("lab-load-reads-changes")
def test_the_load_check_fails_once_a_build_reads_every_unit_miscounts_or_trusts_a_lost_connection() -> None:
    check = fresh_proof.CHECKS["lab-load-reads-changes"]
    kept = queue.Queue.pending_slots
    assert check()
    with patch.object(queue.Queue, "pending_slots", _every_record):
        assert not check()
    with patch.object(queue.Queue, "pending_slots", lambda jobs: dict(list(kept(jobs).items())[1:])):
        assert not check()
    with patch.object(StoreClient, "cuts", return_value=0):
        assert not check()


@pytest.mark.feature("lab-newer-push-ends-mutation")
def test_the_newer_push_check_fails_once_the_mutation_units_stay_or_the_static_unit_goes() -> None:
    check = lab_newer_push.ended
    assert fresh_proof.CHECKS["lab-newer-push-ends-mutation"] is check
    assert check()
    with patch.object(queue.Queue, "retire", return_value=[]):
        assert not check()
    with patch.object(scheduler, "MUTATION_KINDS", frozenset({"stats", "mutant", "static"})):
        assert not check()


@pytest.mark.feature("lab-old-dev-grade-lets-go")
def test_the_old_dev_grade_check_fails_once_its_units_stay_or_go_too_early() -> None:
    check = fresh_proof.CHECKS["lab-old-dev-grade-lets-go"]
    assert check()
    with patch.object(queue.Queue, "retire", return_value=[]):
        assert not check()
    for limit in (0, 2 * merged_retirement.LANE_HELD_MS):
        with patch.object(merged_retirement, "LANE_HELD_MS", limit):
            assert not check()


@pytest.mark.feature("lab-named-head-keeps-mutation")
def test_the_named_head_check_fails_once_its_mutation_units_go_or_outlive_four_hours() -> None:
    check = fresh_proof.CHECKS["lab-named-head-keeps-mutation"]
    assert check()
    with patch.object(named_heads, "named", return_value=False):
        assert not check()
    with patch.object(merged_retirement, "LANE_HELD_MS", 2 * merged_retirement.LANE_HELD_MS):
        assert not check()
    for lost in (True, False):
        with patch.object(named_heads, "_overtaken", return_value=lost):
            assert not check()


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_the_retired_grade_check_fails_once_its_checks_stay_open() -> None:
    check = lab_retired_checks.ended
    assert fresh_proof.CHECKS["lab-retired-grade-ends-its-checks"] is check
    assert check()
    with patch.object(retired_checks, "cancel", return_value=[]):
        assert not check()
    with patch.object(lab_retired_checks._Posts, "post", side_effect=OSError("refused")):
        assert not check()


@pytest.mark.feature("lab-start-keeps-branch-grades")
def test_the_start_check_fails_once_the_branches_are_not_read_or_a_gone_head_stays() -> None:
    check = lab_start_branches.kept
    assert fresh_proof.CHECKS["lab-start-keeps-branch-grades"] is check
    assert check()
    with patch.object(scheduler.MirrorExpander, "branches", return_value=frozenset()):
        assert not check()
    with patch.object(scheduler.stale_heads, "stale", return_value={}):
        assert not check()


@pytest.mark.feature("lab-old-head-branches-first")
def test_the_branch_heads_check_fails_once_the_pull_requests_are_always_read_or_the_branches_never_again() -> None:
    check = lab_branch_heads.asked_before_pulls
    assert fresh_proof.CHECKS["lab-old-head-branches-first"] is check
    assert check()

    def always(port: stale_heads.OpenHeads, repo: str, looked: frozenset[str]) -> frozenset[str]:
        return stale_heads._settled(repo, port.auth(repo)) | port.branches(repo)

    def once(port: stale_heads.OpenHeads, repo: str, looked: frozenset[str]) -> frozenset[str]:
        held = port.branches(repo)
        return held if looked <= held else held | stale_heads._settled(repo, port.auth(repo))

    for reading in (always, once):
        with patch.object(stale_heads.OpenHeads, "__call__", reading):
            assert not check()


@pytest.mark.feature("lab-first-pass-reads-new-heads-first")
def test_the_old_grade_check_fails_once_the_sweep_runs_first_or_takes_every_grade_at_once() -> None:
    check = lab_old_grades.in_parts_after_new_heads
    assert fresh_proof.CHECKS["lab-new-heads-before-old-grades"] is check
    assert check()
    begin = old_grades.Sweep.begin

    def at_once(sweep: old_grades.Sweep, live: Callable[[], set[str]]) -> None:
        begin(sweep, live)
        sweep.part()

    with patch.object(old_grades.Sweep, "begin", at_once):
        assert not check()
    with patch.object(old_grades, "PASSES", 1):
        assert not check()


@pytest.mark.feature("lab-release-lists-refs-once-check")
def test_the_listing_check_fails_once_each_head_lists_for_itself_or_a_later_step_lists_no_more() -> None:
    check = lab_shared_listing.once
    assert fresh_proof.CHECKS["lab-release-lists-refs-once"] is check
    assert check()
    kept: dict[str, Mapping[str, str]] = {}

    def each(repo: str, read: Callable[[], Mapping[str, str]]) -> Mapping[str, str]:
        return read()

    def forever(repo: str, read: Callable[[], Mapping[str, str]]) -> Mapping[str, str]:
        if repo not in kept:
            kept[repo] = read()
        return kept[repo]

    for wrong in (each, forever):
        kept.clear()
        with patch.object(ref_listing, "once", wrong):
            assert not check()


def _every_state(jobs: queue.Queue, waiting: Sequence[str], started: Sequence[str], places: queue.Places) -> bool:
    states = jobs.states([*waiting, *started])
    return set(states[: len(waiting)]) <= {"pending"} and set(states[len(waiting) :]) <= {"pending", "leased"}


@pytest.mark.feature("lab-quiet-pass-reads-no-unit-record-check")
def test_the_quiet_grade_check_fails_once_each_unit_s_record_is_read_or_a_finished_unit_moves_nothing() -> None:
    check = lab_quiet_grades.unread
    assert fresh_proof.CHECKS["lab-quiet-pass-reads-no-unit-record"] is check
    assert check()
    with patch.object(queue.Queue, "stand", _every_state):
        assert not check()
    with patch.object(queue.Queue, "stand", return_value=True):
        assert not check()


@pytest.mark.feature("lab-enqueue-reads-parts-together-check")
def test_the_enqueue_check_fails_once_each_part_of_the_waiting_order_is_read_by_itself() -> None:
    check = lab_enqueue_reads.together
    assert fresh_proof.CHECKS["lab-enqueue-reads-parts-together"] is check
    assert check()
    in_steps = cast(Any, queue.Queue)._in_steps

    def alone(jobs: queue.Queue, *given: Any, ahead: object = (), **options: Any) -> list[str]:
        return in_steps(jobs, *given, **options)

    with patch.object(queue.Queue, "_in_steps", alone):
        assert not check()


@pytest.mark.feature("lab-removal-reads-parts-together-check")
@pytest.mark.parametrize("call", ["drop", "retire"])
def test_the_removal_check_fails_once_one_way_out_reads_each_part_by_itself(call: str) -> None:
    check = lab_enqueue_reads.removed
    assert fresh_proof.CHECKS["lab-removal-reads-parts-together"] is check
    assert check()
    in_steps = cast(Any, queue.Queue)._in_steps

    def alone(jobs: queue.Queue, name: str, *given: Any, ahead: object = (), **options: Any) -> list[str]:
        kept = {} if name == call else {"ahead": ahead}
        return in_steps(jobs, name, *given, **kept, **options)

    with patch.object(queue.Queue, "_in_steps", alone):
        assert not check()
