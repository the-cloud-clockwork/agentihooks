from collections.abc import Mapping, Sequence
from contextlib import redirect_stderr
from importlib import import_module
from io import StringIO
from typing import Any, cast
from unittest.mock import patch

from scripts.swarm import timing
from scripts.tick import registry
from scripts.tick.adapters.fakes import FakeCoordination, FakeHost, fake_tools
from scripts.tick.deadline import Deadline
from scripts.tick.steps import CallStep, host


def _step() -> CallStep:
    import_module("scripts.tick.steps.instruction_expiry")
    return cast(CallStep, next(step for step in registry.steps() if step.name == "instruction expiry"))


def _resumes() -> bool:
    step = _step()
    tools = fake_tools()
    coordination = cast(FakeCoordination, tools.coordination)
    local = cast(FakeHost, tools.host)
    local.answers["run"] = {"enforcements": ["ended"]}
    clock = [0.0]
    box: dict[str, Any] = {}
    values = {
        "tools": tools.for_effects(step.effects),
        "slug": "expiry-check",
        "box": box,
        "deadline": Deadline(1, lambda: clock[0]),
    }
    write = coordination.store_write

    def slow(operation: str, args: Sequence[object], kwargs: Mapping[str, object], *, deadline: Deadline) -> Any:
        found = write(operation, args, kwargs, deadline=deadline)
        if operation == "memory.expire":
            clock[0] = 2.0
        return found

    try:
        with patch.object(coordination, "store_write", slow), timing.pass_record(object(), "expiry-check"):
            unfinished = step.call(None, values.__getitem__)
            host.raise_held(box)
            record = timing.PASS.get()
            successful = record is not None and record["outcome"] == "success"
    except TimeoutError:
        return False
    if (
        not successful
        or box
        or unfinished != ["left instruction expiry unfinished: its deadline expired; the next pass resumes it"]
        or local.calls
    ):
        return False
    values["deadline"] = Deadline.after(5)
    completed = step.call(None, values.__getitem__)
    host.raise_held(box)
    return completed == ["ended 1 runtime enforcements: ended"] and not box and len(local.calls) == 1


def _loud(error: Exception) -> bool:
    step = _step()
    tools = fake_tools()
    box: dict[str, Any] = {}
    values = {
        "tools": tools.for_effects(step.effects),
        "slug": "expiry-check",
        "box": box,
        "deadline": Deadline.after(5),
    }
    with patch.object(tools.host, "run", side_effect=error):
        step.call(None, values.__getitem__)
    try:
        host.raise_held(box)
    except Exception as raised:
        return raised is error
    return False


def holds() -> bool:
    with (
        redirect_stderr(StringIO()),
        patch.object(timing, "finish_pass"),
        patch.object(timing, "pass_error"),
        patch.object(timing, "tick_metrics"),
    ):
        return _resumes() and _loud(TimeoutError("store timed out")) and _loud(ValueError("broken expiry"))
