from typing import Any


def unchecked(preempt: Any, rows: dict, tick: Any) -> Any:
    # ruleid: hub-preemption-unconditional-placement
    return preempt.Seats(rows, tick._ended, tick._current_owner, tick.ready_in_order, preempt._places, tick.claim_view)


def unchecked_keyword(preempt: Any, rows: dict, tick: Any) -> Any:
    # ruleid: hub-preemption-unconditional-placement
    return preempt.Seats(rows, tick._ended, tick._current_owner, tick.ready_in_order, placement=preempt._places)


def checked(preempt: Any, rows: dict, tick: Any, placement: Any) -> Any:
    # ok: hub-preemption-unconditional-placement
    return preempt.Seats(rows, tick._ended, tick._current_owner, tick.ready_in_order, placement, tick.claim_view)
