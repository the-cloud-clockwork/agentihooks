from contextvars import copy_context
from types import MappingProxyType

from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.steps import budgets


def check() -> bool:
    def probe() -> bool:
        step = next(step for step in registry.steps() if step.name == "expert seats")
        for live, expected in (({}, 30.0), ({"expert seats": 3.0}, 30.0), ({"expert seats": 60.0}, 60.0)):
            budgets.LIVE.set(MappingProxyType(live))
            if budgets.budget_of(step.name) != expected or step.budget_s != expected:
                return False
            now = [0.0]
            deadline = Deadline.after(60.0, clock=lambda: now[0]).child(step.budget_s)
            now[0] = 10.0
            if deadline.expired:
                return False
        return True

    return copy_context().run(probe)
