import json
import os
import sys
from collections.abc import Callable
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from time import perf_counter_ns
from typing import Any
from unittest.mock import patch


def record(metrics: dict[str, list[int]], label: str, started: int) -> None:
    value = metrics.setdefault(label, [0, 0])
    value[0] += 1
    value[1] += perf_counter_ns() - started


def measured(function: Callable[..., Any], label: str, metrics: dict[str, list[int]]) -> Callable[..., Any]:
    def invoke(*args: Any, **kwargs: Any) -> Any:
        started = perf_counter_ns()
        try:
            return function(*args, **kwargs)
        finally:
            record(metrics, label, started)

    return invoke


def register(original: Callable[..., Any], mode: str, metrics: dict[str, list[int]], hook: Callable[..., Any]) -> None:
    from tests import dep_inputs

    plugin = getattr(hook, "__self__", None)
    if not isinstance(plugin, dep_inputs.DepInputs) or getattr(hook, "__name__", "") != "audit":
        original(hook)
        return
    if mode == "noaudit":
        return

    def dispatch(event: str, arguments: tuple[Any, ...]) -> None:
        return

    def noopen(event: str, arguments: tuple[Any, ...]) -> None:
        if event in dep_inputs.ESCAPES and (plugin.current is not plugin.shared or plugin.collecting):
            plugin.escape(plugin.current[1], event, sys._getframe(1), arguments)

    def audit(event: str, arguments: tuple[Any, ...]) -> None:
        started = perf_counter_ns()
        try:
            if event == "open":
                plugin.read(arguments[0], arguments[1], sys._getframe(1))
            elif event in dep_inputs.ESCAPES and (plugin.current is not plugin.shared or plugin.collecting):
                plugin.escape(plugin.current[1], event, sys._getframe(1), arguments)
        finally:
            record(metrics, f"audit.{event}", started)

    original({"dispatch": dispatch, "noopen": noopen, "timing": audit}.get(mode, hook))


def collect(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    from tests import dep_inputs

    mode = os.environ["READ_AUDIT_VARIANT"]
    folder = Path(os.environ["MUTATION_STATS_PROFILE_DIR"])
    metrics: dict[str, list[int]] = {}
    try:
        with ExitStack() as stack:
            if mode != "baseline":
                stack.enter_context(
                    patch.object(sys, "addaudithook", partial(register, sys.addaudithook, mode, metrics))
                )
            if mode == "timing":
                for name in ("digesting", "loading"):
                    stack.enter_context(
                        patch.object(dep_inputs, name, measured(getattr(dep_inputs, name), name, metrics))
                    )
                for name in ("read", "importing", "fixture_read", "fixture_owners", "escape"):
                    stack.enter_context(
                        patch.object(
                            dep_inputs.DepInputs, name, measured(getattr(dep_inputs.DepInputs, name), name, metrics)
                        )
                    )
            return function(*args, **kwargs)
    finally:
        (folder / f"audit-{os.getpid()}.json").write_text(json.dumps({"mode": mode, "metrics": metrics}))


def worker(arguments: list[str]) -> None:
    from scripts.ci_mutation import selection
    from tests.mutation_stats_probe import worker as run_worker

    original = selection.collect_shard_stats

    def collect_part(*args: Any, **kwargs: Any) -> Any:
        return collect(original, *args, **kwargs)

    with patch.object(selection, "collect_shard_stats", collect_part):
        run_worker(arguments)


if __name__ == "__main__":
    worker(sys.argv[1:])
