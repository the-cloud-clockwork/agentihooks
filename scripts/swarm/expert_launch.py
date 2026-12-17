"""The launch an expert seat is held to: Claude Code on the Fable model at effort xhigh.

An expert lineage runs one harness, one model and one effort whatever the swarm, a lane setting, a saved handoff
launch or a recorded session says; nobody runs at max.
"""

from dataclasses import replace
from typing import TYPE_CHECKING

from scripts.swarm import session_model

if TYPE_CHECKING:
    from scripts.swarm.model_pick import ModelPick

LANE = "expert"
HARNESS = "claude"
MODEL = "fable"
EFFORTS = ("xhigh",)
DEFAULT_EFFORT = EFFORTS[0]
EFFORT_KEY = "expert_effort"
SOURCE = "expert"


def pin(lane: str, picked: "ModelPick", harness: str, effort: str | None) -> "ModelPick":
    """The pick an expert launches with, whatever was picked, saved or recorded: Fable at xhigh, whatever effort was
    asked for. Another lane's pick comes back unchanged, and an expert launch on
    another harness is refused."""
    if lane != LANE:
        return picked
    if harness != HARNESS:
        from scripts.swarm.tick import SpawnError

        raise SpawnError(f"an expert launches on {HARNESS}, never on {harness or 'no harness'}", "unsupported")
    held = effort if effort in EFFORTS else DEFAULT_EFFORT
    return replace(picked, model=MODEL, effort=held, source=SOURCE, confidence=None)


def on_pin(harness: str, model: str, effort: str) -> bool:
    """Whether a recorded launch is the expert pin, a full Fable model name counting as the Fable alias."""
    return harness == HARNESS and session_model.same(MODEL, model) and effort in EFFORTS
