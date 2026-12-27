from typing import Any


def taken_as_condition(runtime: Any, tick: Any, store: Any, agent: Any) -> list[str]:
    # ruleid: terminate-marker-taken-before-retirement
    if tick.deliberate_exit.take(store, "sw", agent.name):
        if not runtime.retire(agent):
            return []
        return [f"retired {agent.name}" + tick._drop("sw", agent, refund=True)]
    return []


def taken_before_retire(runtime: Any, tick: Any, store: Any, agent: Any) -> list[str]:
    # ruleid: terminate-marker-taken-before-retirement
    tick.deliberate_exit.take(store, "sw", agent.name)
    if not runtime.retire(agent):
        return []
    return [f"retired {agent.name}"]


def taken_once_gone(runtime: Any, tick: Any, store: Any, agent: Any) -> list[str]:
    if tick.deliberate_exit.recorded(store, "sw", agent.name):
        if not runtime.retire(agent):
            return []
        dropped = tick._drop("sw", agent, refund=True)
        if dropped != "refused":
            # ok: terminate-marker-taken-before-retirement
            tick.deliberate_exit.take(store, "sw", agent.name)
        return [f"retired {agent.name}" + dropped]
    return []
