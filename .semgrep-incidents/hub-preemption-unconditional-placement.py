from typing import Any


def unchecked(preempt: Any, rows: dict, tick: Any) -> Any:
    # ruleid: hub-preemption-unconditional-placement
    return preempt.Seats(rows, tick._ended, tick._current_owner, tick.ready_in_order, preempt._places, tick.claim_view)


def default_placement(preempt: Any, rows: dict, tick: Any) -> Any:
    # ruleid: hub-preemption-unconditional-placement
    return preempt.Seats(
        rows, tick._ended, tick._current_owner, tick.ready_in_order, preempt.Placement(), tick.claim_view
    )


def always_eligible(preempt: Any, rows: dict, tick: Any) -> Any:
    # ruleid: hub-preemption-unconditional-placement
    return preempt.Seats(
        rows,
        tick._ended,
        tick._current_owner,
        tick.ready_in_order,
        preempt.Placement(eligible=lambda lane, task, holder: True),
        tick.claim_view,
    )


def checked(preempt: Any, rows: dict, tick: Any, _placement: Any, store: Any, config: Any, slots: Any) -> Any:
    # ok: hub-preemption-unconditional-placement
    return preempt.Seats(
        rows,
        tick._ended,
        tick._current_owner,
        tick.ready_in_order,
        _placement(store, config, 0, slots),
        tick.claim_view,
    )
