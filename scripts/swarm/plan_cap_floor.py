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


def held(config: SwarmConfig, caps: dict[str, int], demand: dict[str, int]) -> dict[str, int]:
    """The autoscale ceilings, each at or under the stored cap once the operator pinned the caps; a stored zero plan
    cap still yields the one plan seat ``ceilings`` grants while plan work is ready."""
    if not config.caps_pinned:
        return caps
    stored = {
        "eng": config.max_eng,
        "ci": config.max_ci,
        "plan": manual(config, demand).max_plan,
        autoscale.REVIEW: config.max_review,
    }
    return {lane: min(value, stored[lane]) if lane in stored else value for lane, value in caps.items()}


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
    store.update(slug, **restored(store.config(slug)))
