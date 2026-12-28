"""Replays the Codex pump test at every garbage collection phase and writes the stack of a test that stands."""

import builtins
import faulthandler
import gc
import json
import os
import signal
import time
import traceback
from pathlib import Path
from typing import Any

import pytest
from _pytest.runner import runtestprotocol

TARGET = "test_an_open_server_request_holds_a_nudge_too"
OUT = open(os.environ["REPLAY_OUT"], "a", buffering=1)  # noqa: SIM115
PHASES = [int(phase) for phase in os.environ["REPLAY_PHASES"].split(",")]
PLANT = bool(os.environ.get("REPLAY_PLANT"))
LIMIT = float(os.environ.get("REPLAY_LIMIT", "10"))
real_setitimer = signal.setitimer
real_import = builtins.__import__
state: dict[str, Any] = {"phase": 0, "collecting": False, "node": "", "armed": False, "target": False}
pad: list[Any] = []


def say(**row: Any) -> None:
    OUT.write(json.dumps(row) + "\n")


def collecting(moment: str, info: Any) -> None:
    state["collecting"] = moment == "start"


def noted(name: str, *args: Any, **kwargs: Any) -> Any:
    if state["collecting"]:
        state["collecting"] = False
        stack = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_stack(limit=9)][:-1]
        say(collected_import=name, node=state["node"], armed=state["armed"], stack=stack)
        state["collecting"] = True
    return real_import(name, *args, **kwargs)


async def never() -> None:
    pass


def arm(which: int, seconds: float) -> Any:
    state["armed"] = bool(seconds)
    if seconds and state["target"]:
        if PLANT:
            gc.collect()
            cell: list[Any] = [never()]
            cell.append(cell)
            del cell
        pad[:] = [[] for _ in range(state["phase"])]
    return real_setitimer(which, seconds)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if order := os.environ.get("REPLAY_ORDER"):
        place = {node: number for number, node in enumerate(Path(order).read_text().splitlines())}
        place[next(item.nodeid for item in items if TARGET in item.nodeid)] = len(place)
        items[:] = sorted((item for item in items if item.nodeid in place), key=lambda item: place[item.nodeid])
        say(wanted=len(place), found=len(items))


def pytest_configure() -> None:
    builtins.__import__ = noted
    gc.callbacks.append(collecting)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    signal.setitimer = arm
    state["node"] = item.nodeid
    if not state["target"]:
        faulthandler.dump_traceback_later(120, exit=True, file=OUT)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> bool | None:
    if TARGET not in item.nodeid:
        return None
    stood = tried = 0
    if not os.environ.get("REPLAY_ORDER"):
        runtestprotocol(item, nextitem=item, log=False)
    faulthandler.cancel_dump_traceback_later()
    ends = time.monotonic() + 90
    say(target=item.nodeid, phases=len(PHASES), generations=gc.get_count(), threshold=gc.get_threshold())
    for phase in PHASES:
        if time.monotonic() > ends:
            break
        tried += 1
        child = os.fork()
        if child == 0:
            state.update(phase=phase, target=True)
            faulthandler.dump_traceback_later(LIMIT, exit=True, file=OUT)
            reports = runtestprotocol(item, nextitem=item, log=False)
            os._exit(0 if all(report.passed for report in reports) else 3)
        code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
        if code:
            say(phase=phase, code=code)
            stood += code == 1
        if stood == 3:
            break
    say(stood=stood, tried=tried)
    return True
