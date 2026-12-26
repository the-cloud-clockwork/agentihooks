from typing import Any


class Registry:
    def __init__(self, reactors: list[Any], detached: list[Any] | None = None) -> None:
        self.reactors = [*reactors, *(detached or [])]


class WaitEnds:
    def __init__(self, clock: Any) -> None:
        self.clock = clock

    def reactors(self) -> list[Any]:
        return [self.clock]


def configured(pulls: Any, clock: Any) -> Registry:
    # ruleid: hub-wait-ends-off-own-loop
    return Registry([pulls, *WaitEnds(clock=clock).reactors()])


def configured_on_loops_of_their_own(pulls: Any, clock: Any) -> Registry:
    # ok: hub-wait-ends-off-own-loop
    return Registry([], detached=[pulls, *WaitEnds(clock=clock).reactors()])
