"""The effort range a swarm holds every lane agent's launch effort inside, never above xhigh; both harnesses' levels
share one rank."""

import sys
from collections.abc import Mapping
from typing import Any, cast

from scripts.swarm import expert_launch

EFFORTS = {"claude": ("low", "medium", "high", "xhigh"), "codex": ("low", "medium", "high", "xhigh")}
DEFAULT = ("medium", "high")
CEILING = "xhigh"
LEVELS = EFFORTS["claude"]
REFUSED = "max"
HELD = "agentihooks: effort max runs at xhigh; nobody runs at max"
LANE_ENV = "AGENTIHOOKS_SWARM_LANE"
MASTER_FLOOR = "xhigh"
OTHER_MASTER = "high"
SLAVE = ("medium", "high")
VARIABLE = "AGENTIHOOKS_SWARM_EFFORT_RANGE"
CODEX_EFFORT = "model_reasoning_effort="


def rank(effort: str | None) -> int | None:
    if effort == REFUSED:
        return len(LEVELS)
    for levels in EFFORTS.values():
        if effort in levels:
            return levels.index(effort)
    return None


def level(effort: str | None) -> str | None:
    found = rank(effort)
    return None if found is None or effort == REFUSED else LEVELS[found]


def held(effort: str) -> str:
    """The effort with a max, stored before max was refused, held at xhigh."""
    return CEILING if effort == REFUSED else effort


def held_lanes(lanes: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The lanes with every stored max effort held at xhigh."""
    return {
        name: {**lane, "effort": CEILING} if lane.get("effort") == REFUSED else lane for name, lane in lanes.items()
    }


def named(harness, effort):
    found = rank(effort)
    return effort if found is None else _at(harness, found)


def _at(harness, found):
    levels = EFFORTS[harness]
    return levels[min(found, len(levels) - 1)]


def of(config):
    return getattr(config, "effort_min", DEFAULT[0]), getattr(config, "effort_max", DEFAULT[1])


def bounds(config: Any, lane: str, front: bool = False) -> tuple[str, ...]:
    """The swarm range; the front door master held at xhigh, every other master at high, a slave medium to high; an
    expert at its environment ceiling."""
    if lane == expert_launch.LANE:
        ceiling = expert_launch.policy().effort_max
        return ceiling, ceiling
    if lane == "slave":
        return SLAVE
    if lane != "master":
        return of(config)
    return master(front)


def master(front: bool) -> tuple[str, str]:
    """A master's range, which no swarm setting moves: the front door seat at xhigh, every other master at high."""
    held = MASTER_FLOOR if front else OTHER_MASTER
    return held, held


def child(config: Any, lane: str, argv: list[str]) -> tuple[str, ...]:
    """The range a launched child re-clamps into: a master or expert is pinned to its chosen launch effort."""
    if lane not in ("master", expert_launch.LANE):
        return bounds(config, lane)
    given = [after for arg, after in zip(argv, argv[1:]) if arg == "--effort"]
    given += [arg.removeprefix(CODEX_EFFORT).replace('"', "") for arg in argv if arg.startswith(CODEX_EFFORT)]
    if lane == expert_launch.LANE:
        held = expert_launch.held(given[-1] if given else None)
        return held, held
    chosen = level(given[-1]) if given else None
    held = chosen or OTHER_MASTER
    return held, held


def clamp(harness: str, effort: str, bounds: tuple[str, ...]) -> str:
    found = rank(effort)
    if found is None:
        return effort
    low, high = (cast(int, rank(edge)) for edge in bounds)
    return _at(harness, min(max(found, low), high, LEVELS.index(CEILING)))


def refusal(bounds: tuple[str, str], lanes: Mapping[str, Mapping[str, Any]]) -> str | None:
    low, high = bounds
    if level(low) not in LEVELS or level(high) not in LEVELS:
        return f"effort-min and effort-max are one of {', '.join(LEVELS)}; nobody runs at max"
    bottom, top = cast(int, rank(low)), cast(int, rank(high))
    if bottom > top:
        return f"effort-min {low} is above effort-max {high}"
    for name, lane in sorted(lanes.items()):
        found = rank(lane.get("effort"))
        if found is not None and not bottom <= found <= top:
            return f"lane {name} effort {lane['effort']} is outside the swarm effort range {low} to {high}"
    return None


def lowered(bounds: tuple[str, str], lanes: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The lanes with every set effort moved inside a valid range; an auto or empty effort and a broken range stay."""
    if refusal(bounds, {}) is not None:
        return lanes
    return {
        name: {**lane, "effort": clamp("claude", lane["effort"], bounds)}
        if rank(lane.get("effort")) is not None
        else lane
        for name, lane in lanes.items()
    }


def parse(text: str) -> tuple[str, str]:
    low, _, high = (CEILING if edge == REFUSED else edge for edge in text.partition(":"))
    return (low, high) if refusal((low, high), {}) is None else DEFAULT


def _without_effort(args):
    kept, skip = [], False
    for arg, after in zip(args, [*args[1:], ""]):
        if skip:
            skip = False
        elif arg == "--effort" or (arg == "-c" and after.startswith("model_reasoning_effort=")):
            skip = True
        elif not arg.startswith(("--effort=", "model_reasoning_effort=")):
            kept.append(arg)
    return kept


def launch_args(agent: str, args: list[str], environ: dict[str, str]) -> list[str]:
    """A launch's agent args: an expert's keep the effort they name, another swarm lane's carry one effort flag clamped
    into the swarm range, any other launch asking for max carries xhigh, others unchanged."""
    from scripts.init_agent import asked_effort, model_effort, model_flags

    asked, lane = asked_effort(agent, args), environ.get(LANE_ENV, "")
    if lane == expert_launch.LANE and agent == expert_launch.HARNESS:
        kept = expert_launch.held(asked or environ.get(f"AGENTIHOOKS_{agent.upper()}_EFFORT"), environ)
        return [*_without_effort(args), *model_flags(agent, effort=kept)]
    refused = (asked or environ.get(f"AGENTIHOOKS_{agent.upper()}_EFFORT")) == REFUSED
    if refused:
        print(HELD, file=sys.stderr)
    if lane:
        effort = clamp(agent, model_effort(agent, args, environ)[1], parse(environ.get(VARIABLE, "")))
    elif refused:
        effort = CEILING
    else:
        return args
    return [*_without_effort(args), *model_flags(agent, effort=effort)]
