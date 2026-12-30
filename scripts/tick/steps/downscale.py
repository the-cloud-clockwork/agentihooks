from collections.abc import Callable
from typing import Any

from scripts.tick import registry
from scripts.tick.step import Lane
from scripts.tick.steps import AGENTS, TASKS, CallStep, budgets, pass_domains


def _forced_downscale(tick: Any, get: Callable[[str], Any]) -> list[str]:
    from scripts.swarm import downscale

    return downscale.run(get("store"), get("slug"), get("doc"), get("now_ms"), get("ledger"), get("runtime"))


registry.register(
    CallStep(
        "forced_downscale",
        "master seats",
        _forced_downscale,
        needs=budgets.OBSERVED | {"reap", "orphans", "settle"},
        reads=frozenset({AGENTS, TASKS}) | pass_domains("doc"),
        writes=frozenset({AGENTS, TASKS}),
        lane=Lane("tick"),
        effects=frozenset({"coordination", "inbox", "ledger", "runtime", "source_control"}),
        feature="forced-downscale",
    )
)
