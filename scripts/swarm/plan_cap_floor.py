"""Planner cap floor: one planner seat while plan work is ready, and the default planner cap over a stored zero."""

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from scripts.swarm import autoscale, templates
from scripts.swarm.store import RedisStore, SwarmConfig


def ceilings(caps: dict[str, int], demand: dict[str, int]) -> dict[str, int]:
    """One plan seat while plan work is ready, taken from the larger of the eng and ci ceilings that hold no urgent
    ready work, and from neither when both hold urgent work; it takes no seat while any lane holds a reservation."""
    if caps["plan"] or not demand.get("plan") or autoscale.reserved_of(demand):
        return caps
    urgent = autoscale.urgent_counts(demand)
    donors = [lane for lane in ("eng", "ci") if not urgent.get(lane)]
    if not donors:
        return {**caps, "plan": 1}
    donor = max(donors, key=lambda lane: caps[lane])
    return {**caps, donor: max(0, caps[donor] - 1), "plan": 1}


def lane_held(config: SwarmConfig, lane: str) -> bool:
    """Whether the stored cap of ``lane`` is a ceiling: the operator set it, or set the eng or ci cap, which holds
    every lane."""
    if lane == "plan":
        return config.caps_pinned or config.plan_cap_held
    if lane == autoscale.REVIEW:
        return config.caps_pinned or config.review_cap_held
    return lane in ("eng", "ci") and config.caps_pinned


def held(config: SwarmConfig, caps: dict[str, int], demand: dict[str, int]) -> dict[str, int]:
    """The autoscale ceilings, each held lane at or under its stored cap; a stored zero plan cap still yields the one
    plan seat ``ceilings`` grants while plan work is ready."""
    return {
        lane: min(value, _stored(config, lane, demand)) if lane_held(config, lane) else value
        for lane, value in caps.items()
    }


def _stored(config: SwarmConfig, lane: str, demand: dict[str, int]) -> int:
    return getattr(manual(config, demand) if lane == "plan" else config, f"max_{lane}")


def within(config: SwarmConfig, demand: autoscale.Demand, live: dict[str, int]) -> autoscale.Demand:
    """The ready work with each held lane counted only up to the seats its cap leaves, so autoscale gives the seats
    past a cap to the other lanes instead of losing them."""
    ready = {
        lane: min(count, max(0, _stored(config, lane, demand) - live.get(lane, 0)))
        if lane_held(config, lane)
        else count
        for lane, count in demand.items()
    }
    urgent = {lane: min(count, ready[lane]) for lane, count in demand.urgent.items()}
    return autoscale.Demand(ready, urgent, demand.reserved, demand.max_agents)


def bounded(config: SwarmConfig, demand: dict[str, int], ready: dict[str, int]) -> str:
    """The reason text naming each lane whose ready work ``within`` cut to its cap, empty when it cut none."""
    cut = [f"{lane} at {_stored(config, lane, demand)}" for lane, count in demand.items() if ready[lane] < count]
    return f" Set caps hold {', '.join(cut)}." if cut else ""


def manual(config: SwarmConfig, demand: dict[str, int]) -> SwarmConfig:
    """A stored zero plan cap counts as one while plan work is ready, and none while a lane holds a reservation."""
    if config.max_plan or not demand.get("plan") or autoscale.reserved_of(demand):
        return config
    return replace(config, max_plan=1)


def open_plans(tasks: Iterable[dict[str, Any]]) -> dict[str, int]:
    return {"plan": sum(task.get("lane") == "plan" and task.get("state") == "open" for task in tasks)}


def restored(config: SwarmConfig, changes: dict[str, Any] | None = None) -> dict[str, int]:
    """The default plan cap for a stored zero, on a start or on a set that raises the eng or ci cap and names no
    plan cap."""
    named = changes or {}
    raised = changes is None or any(named.get(lane, 0) > getattr(config, lane) for lane in ("max_eng", "max_ci"))
    if config.max_plan or "max_plan" in named or not raised:
        return {}
    return {"max_plan": templates.DEFAULT_CAPS["plan"]}


def restore(store: RedisStore, slug: str) -> None:
    """Write the default plan cap over a stored zero as the swarm starts."""
    store.apply(slug, {}, restored(store.config(slug)))
