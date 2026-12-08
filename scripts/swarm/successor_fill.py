"""Fill a lane successor's saved launch with the lane model and an effort inside the swarm range before placement."""

from importlib import import_module
from typing import Any

from scripts.swarm import model_pick
from scripts.swarm.store import SwarmConfig
from scripts.swarm_v2 import front_door

effort_range: Any = import_module("scripts.swarm.effort_range")
default_models: Any = import_module("scripts.swarm.default_models")


def lane_model(chosen: dict[str, Any]) -> str:
    """The lane's pinned model, or an empty string when the lane leaves it automatic."""
    model = chosen.get("model") or ""
    return "" if model == "auto" else model


def filled(saved: dict[str, Any], config: SwarmConfig, lane: str, front: bool = False) -> dict[str, Any]:
    """A saved launch whose empty model takes a lane model its harness runs and empty effort the range effort."""
    harness: Any = saved.get("harness")
    if harness not in effort_range.EFFORTS or (saved.get("model") and saved.get("effort")):
        return saved
    settings: Any = config
    chosen: dict[str, Any] = settings.lanes.get(lane, {})
    bounds: tuple[str, str] = effort_range.bounds(config, lane, front)
    wanted = chosen.get("effort") if effort_range.rank(chosen.get("effort")) is not None else bounds[0]
    fallback = default_models.model(config, harness)
    return {
        **saved,
        "model": saved.get("model") or model_pick.suited(harness, lane_model(chosen), fallback),
        "effort": saved.get("effort") or effort_range.clamp(harness, wanted, bounds),
    }


def task(primed: dict[str, Any], config: SwarmConfig, lane: str) -> dict[str, Any]:
    """The primed task with its handoff envelope launch filled for the lane."""
    envelope: dict[str, Any] = primed.get("handoff_envelope") or {}
    if not envelope.get("launch"):
        return primed
    front = front_door.holds(config.slug, primed.get("seat", ""))
    return {**primed, "handoff_envelope": {**envelope, "launch": filled(envelope["launch"], config, lane, front)}}
