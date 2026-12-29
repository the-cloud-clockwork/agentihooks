"""The launch an expert seat is held to: Claude Code on the Fable model at effort xhigh or high.

An expert lineage runs one harness and one model whatever the swarm, a lane setting, a saved handoff launch or a
recorded session says. Its effort is the lineage's own: xhigh unless its start asked for high. A start asking for max
is refused; a stored record still holding max, from before this held, comes back as xhigh wherever it is read. No
lane, the expert lane included, ever runs at max.
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from scripts.swarm import session_model

if TYPE_CHECKING:
    from scripts.swarm.model_pick import ModelPick

LANE = "expert"
HARNESS = "claude"
MODEL = "fable"
EFFORTS = ("high", "xhigh")
DEFAULT_EFFORT = "xhigh"
EFFORT_KEY = "expert_effort"
SOURCE = "expert"
NO_FABLE = "no Claude account can run Fable for this expert"
RETRY_MS = 15 * 60 * 1000


def held(effort: str | None) -> str:
    """A stored effort no longer run: xhigh for an old max, itself otherwise."""
    return effort if effort in EFFORTS else DEFAULT_EFFORT


def pin(lane: str, picked: "ModelPick", harness: str, effort: str | None) -> "ModelPick":
    """The pick an expert launches with, whatever was picked, saved or recorded: Fable at the effort asked for when
    that is high or xhigh and at xhigh otherwise. Another lane's pick comes back unchanged, and an expert launch on
    another harness is refused."""
    if lane != LANE:
        return picked
    if harness != HARNESS:
        from scripts.swarm.tick import SpawnError

        raise SpawnError(f"an expert launches on {HARNESS}, never on {harness or 'no harness'}", "unsupported")
    kept = held(effort)
    return replace(picked, model=MODEL, effort=kept, source=SOURCE, confidence=None)


def holds(lane: str, harness: str, effort: str) -> bool:
    """Whether a launch that names this effort is an expert's, which keeps it where any other launch is clamped."""
    return lane == LANE and harness == HARNESS and effort in EFFORTS


def on_pin(harness: str, model: str, effort: str) -> bool:
    """Whether a recorded launch is the expert pin, a full Fable model name counting as the Fable alias."""
    return harness == HARNESS and session_model.same(MODEL, model) and effort in EFFORTS


def waits(failure: Mapping[str, Any], now_ms: int) -> str:
    """Why the next start waits: the last one was refused for Fable under a quarter hour ago. Empty otherwise."""
    reason = str(failure.get("reason", ""))
    return reason if NO_FABLE in reason and now_ms - int(failure["at"]) < RETRY_MS else ""
