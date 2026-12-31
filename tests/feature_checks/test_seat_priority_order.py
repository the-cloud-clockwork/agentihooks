from dataclasses import replace
from typing import Any

import pytest

from scripts import seat_priority as p
from scripts.feature_checks import preempt_spares_pushed_work, seat_priority_order
from scripts.hive import account_slots, admission
from scripts.hub import seat_recovery
from scripts.swarm import fresh_proof, local_slots

pytestmark = pytest.mark.feature("seat-priority-hive-order")
CHECK = "seat-priority-one-order"


@pytest.mark.feature("seat-priority-hive-order")
def test_the_registered_check_exercises_actual_priority_resources() -> None:
    assert fresh_proof.CHECKS[CHECK] is seat_priority_order.check
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("seat-priority-hive-order")
def test_the_check_refuses_an_ignored_priority_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    def allow(_request: p.Request, _room: p.Room) -> p.Decision:
        return p.Decision(True)

    monkeypatch.setattr(p, "decide", allow)
    assert seat_priority_order.check() is False


@pytest.mark.feature("seat-priority-hive-order")
def test_the_check_refuses_own_reservation_double_counting(monkeypatch: pytest.MonkeyPatch) -> None:
    decide = p.decide

    def without_credit(request: p.Request, room: p.Room) -> p.Decision:
        return decide(request, replace(room, own=0))

    monkeypatch.setattr(p, "decide", without_credit)
    assert seat_priority_order.check() is False


@pytest.mark.feature("seat-priority-hive-order")
def test_the_check_refuses_a_finished_record_holding_room(monkeypatch: pytest.MonkeyPatch) -> None:
    def occupied(*args: Any, **kwargs: Any) -> int:
        return 0

    monkeypatch.setattr(admission, "physical_room", occupied)
    assert seat_priority_order.check() is False


@pytest.mark.feature("seat-priority-hive-order")
def test_the_check_refuses_a_named_hive_losing_affinity(monkeypatch: pytest.MonkeyPatch) -> None:
    decide = p.decide

    def without_affinity(request: p.Request, room: p.Room) -> p.Decision:
        return decide(replace(request, hive=""), room)

    monkeypatch.setattr(p, "decide", without_affinity)
    assert seat_priority_order.check() is False


@pytest.mark.feature("seat-priority-hive-order")
def test_the_check_refuses_an_account_grant_without_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    def admitted(*args: Any, **kwargs: Any) -> str:
        return "unexpected"

    monkeypatch.setattr(account_slots.Slots, "take", admitted)
    assert seat_priority_order.check() is False


@pytest.mark.feature("seat-priority-hive-order")
def test_the_check_refuses_a_local_slot_without_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    def admitted(*args: Any, **kwargs: Any) -> int:
        return 0

    monkeypatch.setattr(local_slots, "claim", admitted)
    assert seat_priority_order.check() is False


@pytest.mark.feature("seat-priority-hive-order")
def test_the_check_refuses_a_missing_overdue_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(*args: Any, **kwargs: Any) -> int:
        return 0

    monkeypatch.setattr(seat_recovery, "run", silent)
    assert seat_priority_order.check() is False


@pytest.mark.feature("seat-priority-hive-order")
def test_the_check_refuses_unpushed_work_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preempt_spares_pushed_work, "spared", lambda: False)
    assert seat_priority_order.check() is False
