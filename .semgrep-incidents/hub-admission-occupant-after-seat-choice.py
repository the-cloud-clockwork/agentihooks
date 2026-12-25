from typing import Any


def claim_reading_the_occupant_late(store: Any, tick: Any, slug: str, record: Any) -> Any:
    taken = {agent.seat for agent in store.agents(slug)}
    seat = tick._free_seat(slug, "eng", taken, "")
    # ruleid: hub-admission-occupant-after-seat-choice
    previous = store.execution_occupants(slug).get(seat)
    return store.start_execution(slug, record, previous.execution_id if previous else "")


def claim_reading_the_occupants_first(store: Any, tick: Any, slug: str, record: Any) -> Any:
    # ok: hub-admission-occupant-after-seat-choice
    occupants = store.execution_occupants(slug)
    taken = {agent.seat for agent in store.agents(slug)}
    seat = tick._free_seat(slug, "eng", taken, "")
    previous = occupants.get(seat)
    return store.start_execution(slug, record, previous.execution_id if previous else "")
