"""Record a queue shard replay's collection cost, with or without the controller shard plan handoff.

Loaded with `-p tests.collect_ab_probe` into a nested two worker pytest run. COLLECT_AB_REBUILD=1 removes the plan the
controller hands each worker, so workers rebuild it as they did before the handoff. The controller reads the container
CPU counter (cgroup cpu.stat usage_usec, the counter cadvisor exports) when xdist prints "created" and when the last
worker finishes collection, the window the merge group measurement uses. Each worker reports its own process CPU at
the end of collection and the CPU its shard plan call took. Reports go to COLLECT_AB_DIR.
"""

import json
import os
import sys
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

PHASES: dict[str, float] = {}
WINDOW: dict[str, float] = {}
FINISHED: list[str] = []


def container_cpu() -> float:
    """Return the container's cumulative CPU seconds from cgroup v2, or -1 when it cannot be read."""
    try:
        for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines():
            if line.startswith("usage_usec "):
                return int(line.split()[1]) / 1_000_000
    except OSError:
        pass
    return -1.0


def mark(name: str) -> None:
    WINDOW[f"{name}_wall"] = time.monotonic()
    WINDOW[f"{name}_container_cpu"] = container_cpu()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_load_initial_conftests(early_config: Any, parser: Any, args: list[str]) -> Generator[None, None, None]:
    yield
    conftest = sys.modules["tests.conftest"]
    original = conftest._shard_files

    def plan(config: Any) -> frozenset[str]:
        started = time.process_time()
        result = original(config)
        PHASES["shard_plan"] = PHASES.get("shard_plan", 0.0) + time.process_time() - started
        return result

    setattr(conftest, "_shard_files", plan)


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_xdist_setupnodes(config: Any, specs: Any) -> None:
    mark("created")


@pytest.hookimpl(trylast=True, optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    if os.environ.get("COLLECT_AB_REBUILD") == "1":
        node.workerinput.pop("shard_plan", None)


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_xdist_node_collection_finished(node: Any, ids: list[str]) -> None:
    FINISHED.append(node.gateway.id)
    if len(FINISHED) == 2:
        mark("dispatch")


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_finish(session: Any) -> Generator[None, None, None]:
    yield
    PHASES["process_cpu_at_collection_end"] = time.process_time()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_sessionfinish(session: Any, exitstatus: int) -> Generator[None, None, None]:
    yield
    role = getattr(session.config, "workerinput", {}).get("workerid", "controller")
    report: dict[str, Any] = {"role": role, "pid": os.getpid(), "phases": PHASES, "exitstatus": int(exitstatus)}
    if role == "controller" and {"created_wall", "dispatch_wall"} <= WINDOW.keys():
        report["window_wall"] = WINDOW["dispatch_wall"] - WINDOW["created_wall"]
        if WINDOW["created_container_cpu"] >= 0 and WINDOW["dispatch_container_cpu"] >= 0:
            report["window_container_cpu"] = WINDOW["dispatch_container_cpu"] - WINDOW["created_container_cpu"]
    folder = Path(os.environ["COLLECT_AB_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{role}.json").write_text(json.dumps(report, indent=2))
