"""Live check that a started expert runs at the effort its lineage asked for, asked of the installed launch steps and of
every working expert, that the same steps now coerce a requested max for an expert to xhigh the same as every other
lane, and that no other lane ever reaches max."""

import contextlib
import io
import json
import os
from dataclasses import asdict
from typing import Any, cast
from unittest.mock import MagicMock

from scripts.feature_checks import expert_launch_pin
from scripts.swarm import expert_launch

MAX = "max"
OTHERS = ("eng", "ci", "plan", "master", "slave", "dispatch")


def _launched(lane: str, effort: str = MAX) -> set[str]:
    """The effort each launch step hands on for the requested effort."""
    from scripts import init_agent, select_profile
    from scripts.swarm import effort_range, expert_launch, model_pick, runtime

    spawn, profile = cast(Any, runtime), cast(Any, select_profile)
    environ = {**os.environ, effort_range.LANE_ENV: lane, effort_range.VARIABLE: "xhigh:xhigh"}
    args = ["--effort", effort]
    asked = model_pick.ModelPick(expert_launch.MODEL, effort, source="handoff")
    picked = expert_launch.pin(lane, asked, expert_launch.HARNESS, effort)
    return {
        spawn._model_args(expert_launch.HARNESS, picked.__dict__, {}, ("xhigh", "xhigh"))[-1],
        effort_range.launch_args(expert_launch.HARNESS, args, environ)[-1],
        init_agent.model_effort(expert_launch.HARNESS, args, environ)[1],
        profile._effort(expert_launch.HARNESS, effort, lane),
    }


def _resumed(effort: str = MAX) -> str:
    """The stored lineage effort a resume keeps over the session's last reported xhigh."""
    from scripts.swarm import expert_launch, expert_lineage
    from scripts.swarm.store import AgentRecord

    lineage = expert_lineage.Lineage(
        "expert-1", "expert-1@probe", "", "", "", effort, expert_lineage.RUNNING, "operator", 1
    )
    store = MagicMock()
    store.redis.hget.return_value = json.dumps(asdict(lineage))
    agent = AgentRecord("expert@a1b2c3-0001", expert_launch.LANE, lineage.id, effort="xhigh")
    return expert_lineage.resumed(store, "probe", agent).effort


def kept() -> bool:
    if not all(effort in expert_launch.EFFORTS for effort in ("medium", "high", "xhigh")):
        return False
    selected = expert_launch.held("high")
    ceiling = expert_launch.policy().effort_max
    steps = _launched("expert", "high") == {selected} and _resumed("high") == selected
    coerced = _launched("expert", MAX) == {ceiling} and _resumed(MAX) == ceiling
    held = all(MAX not in _launched(lane) for lane in OTHERS)
    if not (steps and coerced and held):
        return False
    with contextlib.redirect_stdout(io.StringIO()):
        return expert_launch_pin.main() == 0
