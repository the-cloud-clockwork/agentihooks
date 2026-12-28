import contextlib
import json
import os
import time
from collections.abc import Callable
from typing import TypedDict, cast

from scripts.events.request_counts import program_file
from scripts.events.tls_first import mark

PROGRAMS = frozenset({"hooks", "agentihooks", "claude", "codex", "copilot", "python", "pytest"})
ERRORS = frozenset(
    {
        "TimeoutError",
        "ConnectionError",
        "ConnectionRefusedError",
        "ConnectionResetError",
        "ConnectionAbortedError",
        "BrokenPipeError",
        "OSError",
        "StoreSilent",
        "unknown",
    }
)


class Failure(TypedDict):
    program: str
    pid: int
    step: str
    budget_s: float | None
    error: str


def describe(step: str, budget_s: float | None, error: BaseException) -> Failure:
    program = program_file()
    for _ in range(4):
        if error.__cause__ is None:
            break
        error = error.__cause__
    kind = type(error).__name__
    return {
        "program": program if program in PROGRAMS else "python",
        "pid": os.getpid(),
        "step": step,
        "budget_s": budget_s,
        "error": kind if kind in ERRORS else "unknown",
    }


def keep(what: str, failure: Failure) -> None:
    with contextlib.suppress(OSError):
        mark(what).write_text(json.dumps(failure), encoding="utf-8")


def previous(what: str) -> tuple[Failure | str, float | None]:
    age_s = None
    try:
        with mark(what).open("rb") as source:
            age_s = max(0.0, time.time() - os.fstat(source.fileno()).st_mtime)
            value = json.loads(source.read(1024))
    except (OSError, ValueError):
        return "unknown", age_s
    match value:
        case {"program": str(program), "pid": int(pid), "step": str(step), "budget_s": budget, "error": str(error)}:
            if (
                program in PROGRAMS
                and type(pid) is int
                and pid > 0
                and step in {"opening", "gate"}
                and (budget is None or type(budget) in {int, float} and 0 <= budget < 86400)
                and error in ERRORS
            ):
                return {"program": program, "pid": pid, "step": step, "budget_s": budget, "error": error}, age_s
        case _:
            return "unknown", age_s
    return "unknown", age_s


def report(current: Failure, prior: Failure | str, age_s: float | None) -> None:
    from hooks import common

    facts = {"current": current, "previous": prior, "previous_age_s": age_s}
    write = cast(Callable[[str], None], getattr(common, "log"))
    write(f"nats host hold {json.dumps(facts)}")
