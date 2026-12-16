"""The delivery steps of the tick: start the weekly delivery report once its week has ended, and start the 48 hour
judgement of each registered hold once it is due. Both read GitHub in a detached job the tick never waits for."""

from typing import Any

from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep
from scripts.tick.steps.host import Get, held

WEEK_JOB = "delivery week"
HOLD_JOB = "hold expiry"


def _started(cli: Any, get: Get, job: str, started: str) -> list[str]:
    tools: Tools | None = get("tools")
    if tools is None:
        return []
    deadline: Deadline = get("deadline")
    return [started] if tools.host.run({"job": job, "now_ms": cli.now_ms()}, deadline=deadline) is True else []


def _delivery_week(cli: Any, get: Get) -> list[str]:
    """Start the detached computation of the last ended week's delivery report when it holds no complete one."""
    return _started(cli, get, WEEK_JOB, "started the weekly delivery report")


registry.register(
    CallStep(
        "delivery week",
        "wrapper phases",
        held(_delivery_week),
        needs=frozenset(),
        reads=frozenset(),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"host"}),
        feature="swarm-weekly-delivery-metrics",
    )
)


def _hold_expiry(cli: Any, get: Get) -> list[str]:
    """Start the detached 48 hour judgement of the registered holds when one is due."""
    return _started(cli, get, HOLD_JOB, "started the hold expiry judgement")


registry.register(
    CallStep(
        "hold expiry",
        "wrapper phases",
        held(_hold_expiry),
        needs=frozenset(),
        reads=frozenset(),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"host"}),
        feature="swarm-fix-hold-metric-expiry",
    )
)
