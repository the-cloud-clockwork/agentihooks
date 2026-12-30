"""The instruction expiry step of the tick: culture lines, seat notes, runtime enforcements and runtime conditions
whose seven day time to live ran out leave what agents are given."""

from typing import Any, cast

from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep
from scripts.tick.steps.host import Get, held, resumed

JOB = "instruction expiry"


def _culture(tools: Tools, slug: str, now: int, deadline: Deadline) -> list[str]:
    ended: list[str] = tools.coordination.store_write("culture.expire", (slug, now), {}, deadline=deadline) or []
    return [f"ended {len(ended)} culture lines by age"] if ended else []


def _notes(tools: Tools, slug: str, now: int, deadline: Deadline) -> list[str]:
    try:
        retired: dict[str, int] = (
            tools.coordination.store_write("memory.expire", (slug, now), {}, deadline=deadline) or {}
        )
    except RuntimeError as exc:
        return [f"skipped seat note expiry: {exc}"]
    count = sum(retired.values())
    return [f"retired {count} seat notes by age or cap"] if count else []


def _local(tools: Tools, now: int, deadline: Deadline) -> list[str]:
    result = tools.host.run({"job": JOB, "now_ms": now}, deadline=deadline)
    if not isinstance(result, dict):
        return []
    ended = cast(dict[str, list[str]], result)
    return [f"ended {len(names)} runtime {kind}: {' '.join(names)}" for kind, names in sorted(ended.items()) if names]


def _instruction_expiry(cli: Any, get: Get) -> list[str]:
    """End the swarm's culture lines and seat notes and the host's runtime enforcements and conditions past their
    time to live."""
    tools: Tools | None = get("tools")
    if tools is None:
        return []
    slug: str = get("slug")
    deadline: Deadline = get("deadline")
    now: int = cli.now_ms()
    return [*_culture(tools, slug, now, deadline), *_notes(tools, slug, now, deadline), *_local(tools, now, deadline)]


registry.register(
    CallStep(
        "instruction expiry",
        "wrapper phases",
        held(resumed("instruction expiry", _instruction_expiry)),
        needs=frozenset(),
        reads=frozenset(),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"coordination", "host"}),
        feature="instruction-expiry",
    )
)
