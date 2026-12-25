"""Live check that a started expert runs at the effort its lineage asked for, asked of the installed launch steps and of
every working expert, and that the same steps hold a max for any other lane at xhigh or under."""

import contextlib
import io
import json
from dataclasses import asdict
from typing import Any, cast
from unittest.mock import MagicMock

from scripts.feature_checks import expert_launch_pin

MAX = "max"
ASKED = ["--effort", MAX]
OTHERS = ("eng", "ci", "plan", "master", "slave", "dispatch")


def _launched(lane: str) -> set[str]:
    """The effort each launch step hands on for a launch of the lane that asks for max."""
    from scripts import init_agent, select_profile
    from scripts.swarm import effort_range, expert_launch, model_pick, runtime

    spawn, profile = cast(Any, runtime), cast(Any, select_profile)
    environ = {effort_range.LANE_ENV: lane, effort_range.VARIABLE: "xhigh:xhigh"}
    asked = model_pick.ModelPick(expert_launch.MODEL, MAX, source="handoff")
    picked = expert_launch.pin(lane, asked, expert_launch.HARNESS, MAX)
    return {
        spawn._model_args(expert_launch.HARNESS, picked.__dict__, {}, ("xhigh", "xhigh"))[-1],
        effort_range.launch_args(expert_launch.HARNESS, ASKED, environ)[-1],
        init_agent.model_effort(expert_launch.HARNESS, ASKED, environ)[1],
        profile._effort(expert_launch.HARNESS, MAX, lane),
    }


def _resumed() -> str:
    """The effort an expert of a lineage saved at max resumes at when its session last reported xhigh."""
    from scripts.swarm import expert_launch, expert_lineage
    from scripts.swarm.store import AgentRecord

    lineage = expert_lineage.Lineage(
        "expert-1", "expert-1@probe", "", "", "", MAX, expert_lineage.RUNNING, "operator", 1
    )
    store = MagicMock()
    store.redis.hget.return_value = json.dumps(asdict(lineage))
    agent = AgentRecord("expert@a1b2c3-0001", expert_launch.LANE, lineage.id, effort="xhigh")
    return expert_lineage.resumed(store, "probe", agent).effort


def kept() -> bool:
    """Whether every launch step and a resume keep an expert's max, no step lets another lane reach it, and each
    working expert runs at its lineage's effort."""
    steps = _launched("expert") == {MAX} and _resumed() == MAX
    held = all(MAX not in _launched(lane) for lane in OTHERS)
    if not (steps and held):
        return False
    with contextlib.redirect_stdout(io.StringIO()):
        return expert_launch_pin.main() == 0
