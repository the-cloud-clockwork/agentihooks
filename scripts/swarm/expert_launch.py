"""The launch an expert seat is held to: Claude Code on the Fable model at effort xhigh or high.

An expert lineage runs one harness and one model whatever the swarm, a lane setting, a saved handoff launch or a
recorded session says. Its effort is the lineage's own: xhigh unless its start asked for high. A start asking for max
is refused; a stored record still holding max, from before this held, comes back as xhigh wherever it is read. No
lane, the expert lane included, ever runs at max.
"""

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from scripts.swarm import session_model

if TYPE_CHECKING:
    from scripts.swarm.model_pick import ModelPick

LANE = "expert"
HARNESS = "claude"
MODEL = "fable"
EFFORTS = ("medium", "high", "xhigh")
DEFAULT_EFFORT = "high"
CAP_VARIABLE = "AGENTIHOOKS_EXPERT_AGENT_CAP"
EFFORT_VARIABLE = "AGENTIHOOKS_EXPERT_EFFORT_MAX"
EFFORT_KEY = "expert_effort"
SOURCE = "expert"
NO_FABLE = "no Claude account can run Fable for this expert"
RETRY_MS = 15 * 60 * 1000


@dataclass(frozen=True)
class Policy:
    cap: int
    effort_max: str
    cap_source: str
    effort_source: str


def policy(environ: Mapping[str, str] | None = None) -> Policy:
    values = os.environ if environ is None else environ
    effort = values.get(EFFORT_VARIABLE)
    effort_source = EFFORT_VARIABLE if effort is not None else "default"
    if effort is None:
        effort = DEFAULT_EFFORT
    elif effort not in EFFORTS:
        print(f"{EFFORT_VARIABLE}={effort!r} refused: use medium, high or xhigh; using high", file=sys.stderr)
        effort_source = f"{EFFORT_VARIABLE} refused; default"
        effort = DEFAULT_EFFORT
    given = values.get(CAP_VARIABLE)
    cap_source = CAP_VARIABLE if given is not None else "default"
    cap = 2
    if given is not None:
        try:
            if not given.isascii() or not given.isdecimal():
                raise ValueError
            cap = int(given)
        except ValueError:
            print(f"{CAP_VARIABLE}={given!r} refused: use a whole number from 0; using 2", file=sys.stderr)
            cap_source = f"{CAP_VARIABLE} refused; default"
    return Policy(cap, effort, cap_source, effort_source)


def held(effort: str | None, environ: Mapping[str, str] | None = None) -> str:
    ceiling = policy(environ).effort_max
    return effort if effort in EFFORTS and EFFORTS.index(effort) <= EFFORTS.index(ceiling) else ceiling


def pin(lane: str, picked: "ModelPick", harness: str, effort: str | None) -> "ModelPick":
    if lane != LANE:
        return picked
    if harness != HARNESS:
        from scripts.swarm.tick import SpawnError

        raise SpawnError(f"an expert launches on {HARNESS}, never on {harness or 'no harness'}", "unsupported")
    kept = held(effort)
    return replace(picked, model=MODEL, effort=kept, source=SOURCE, confidence=None)


def holds(lane: str, harness: str, effort: str) -> bool:
    """Whether a launch that names this effort is an expert's, which keeps it where any other launch is clamped."""
    return lane == LANE and harness == HARNESS and effort in EFFORTS and effort == held(effort)


def on_pin(harness: str, model: str, effort: str) -> bool:
    """Whether a recorded launch is the expert pin, a full Fable model name counting as the Fable alias."""
    return harness == HARNESS and session_model.same(MODEL, model) and effort in EFFORTS and effort == held(effort)


def waits(failure: Mapping[str, Any], now_ms: int) -> str:
    """Why the next start waits: the last one was refused for Fable under a quarter hour ago. Empty otherwise."""
    reason = str(failure.get("reason", ""))
    return reason if NO_FABLE in reason and now_ms - int(failure["at"]) < RETRY_MS else ""
