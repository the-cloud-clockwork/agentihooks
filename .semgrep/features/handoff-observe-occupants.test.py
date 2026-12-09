from typing import Any


def observe(store: Any, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        # ruleid: feature-handoff-observe-occupants
        store.seats.occupant(row["seat"])


class Batched:
    def observe(self, store: Any, rows: list[dict[str, Any]]) -> None:
        # ok: feature-handoff-observe-occupants
        occupants = store.seats.occupants(row["seat"] for row in rows)
        for row in rows:
            occupants[row["seat"]]


def attach(store: Any, seat: str) -> Any:
    # ok: feature-handoff-observe-occupants
    return store.seats.occupant(seat)
