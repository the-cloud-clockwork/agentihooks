from typing import Any


def unchecked(preempt: Any, rows: dict, tick: Any) -> Any:
    # ruleid: hub-preemption-unconditional-placement
    return preempt.Seats(rows, tick._ended, tick._current_owner, tick.ready_in_order, preempt._places, tick.claim_view)


def always_eligible(preempt: Any, rows: dict, tick: Any) -> Any:
    # ruleid: hub-preemption-unconditional-placement
    return preempt.Seats(
        rows,
        tick._ended,
        tick._current_owner,
        tick.ready_in_order,
        preempt._places,
        tick.claim_view,
        eligible=lambda lane, task, holder: True,
    )


def checked(preempt: Any, rows: dict, tick: Any, _eligible: Any, store: Any, config: Any, slots: Any) -> Any:
    # ok: hub-preemption-unconditional-placement
    return preempt.Seats(
        rows,
        tick._ended,
        tick._current_owner,
        tick.ready_in_order,
        preempt._places,
        tick.claim_view,
        eligible=_eligible(store, config, 0, slots),
    )
