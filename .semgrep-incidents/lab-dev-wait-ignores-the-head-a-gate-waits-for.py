from collections.abc import Callable, Mapping
from typing import Any

LANE = "lane:dev"
Waits = Callable[[Any, Mapping[str, Mapping[str, Any]], Any, str], bool]


def _decided(state: Any) -> bool:
    return all(slot.outcome for slot in state.deciding)


def waits_for_every_unit() -> Waits:
    # ruleid: lab-dev-wait-ignores-the-head-a-gate-waits-for
    def waits(engine: Any, origins: Mapping[str, Mapping[str, Any]], request: Any, name: str) -> bool:
        origin = origins.get(engine.client.get(LANE))
        return origin is not None and origin["head"] != request.head

    return waits


def lets_the_head_a_gate_waits_for_pass() -> Waits:
    # ok: lab-dev-wait-ignores-the-head-a-gate-waits-for
    def waits(engine: Any, origins: Mapping[str, Mapping[str, Any]], request: Any, name: str) -> bool:
        run = engine.client.get(LANE)
        origin = origins.get(run)
        if origin is None or origin["head"] == request.head:
            return False
        if not name.startswith(f"{request.repo}|dev|3|"):
            return True
        state = engine.grade(run)
        return state is None or not _decided(state)

    return waits
