import json
import os
import resource
import sys
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

START = time.process_time()
PHASES: dict[str, float] = {}
COUNTS: dict[str, int] = {}


def add(phase: str, started: float) -> None:
    PHASES[phase] = PHASES.get(phase, 0.0) + time.process_time() - started


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_load_initial_conftests(early_config: Any, parser: Any, args: list[str]) -> Generator[None, None, None]:
    started = time.process_time()
    yield
    add("initial_conftests", started)
    conftest = sys.modules["tests.conftest"]
    original_plan = conftest._shard_files

    def plan(config: Any) -> frozenset[str]:
        started = time.process_time()
        result = original_plan(config)
        add("shard_plan", started)
        return result

    setattr(conftest, "_shard_files", plan)
    from tests.dep_inputs import DepInputs

    original_imports = DepInputs.module_imports
    original_finish = DepInputs.pytest_collection_finish

    def imports(self: Any, path: str) -> tuple[set[str], bool]:
        COUNTS["module_import_calls"] = COUNTS.get("module_import_calls", 0) + 1
        if path not in self.parsed:
            COUNTS["module_parse_misses"] = COUNTS.get("module_parse_misses", 0) + 1
        started = time.process_time()
        result = original_imports(self, path)
        add("dependency_imports", started)
        return result

    def finish(self: Any, session: Any) -> None:
        started = time.process_time()
        original_finish(self, session)
        add("dependency_finish", started)

    DepInputs.module_imports = imports
    DepInputs.pytest_collection_finish = finish


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: Any) -> None:
    PHASES["pre_configure"] = time.process_time() - START


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session: Any) -> None:
    add("configure", START + PHASES["pre_configure"])


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection(session: Any) -> Generator[None, Any, Any]:
    started = time.process_time()
    result = yield
    add("collection_total", started)
    return result


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_modifyitems(config: Any, items: list[Any]) -> Generator[None, None, None]:
    started = time.process_time()
    yield
    add("modifyitems", started)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_finish(session: Any) -> Generator[None, None, None]:
    started = time.process_time()
    yield
    add("finish_hooks", started)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_sessionfinish(session: Any, exitstatus: int) -> Generator[None, None, None]:
    yield
    role = getattr(session.config, "workerinput", {}).get("workerid", "controller")
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    report = {
        "pid": os.getpid(),
        "role": role,
        "shard": session.config.getoption("shard"),
        "cpu_seconds": time.process_time() - START,
        "children_cpu_seconds": children.ru_utime + children.ru_stime,
        "phases": PHASES,
        "counts": COUNTS,
        "exitstatus": int(exitstatus),
    }
    folder = Path(os.environ["COLLECTION_CPU_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{role}-{os.getpid()}.json").write_text(json.dumps(report, indent=2))
