"""Run code of another package so that neither its failure nor its silence reaches the caller."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from typing import Generic, TypeVar

from hooks.secrets import redact

DEADLINE_S = 5.0
T = TypeVar("T")


@dataclass(frozen=True)
class Outcome(Generic[T]):
    """An answer, or the reason there is none; ``fault`` names the kind of failure and ``detail`` is for the log,
    with every secret in it masked."""

    answer: T | None = None
    fault: str = ""
    detail: str = ""
    hung: bool = False


def attempt(step: Callable[[], T], seconds: float = DEADLINE_S) -> Outcome[T]:
    """The step's answer from a thread of its own. A step still running at the deadline is left behind: a hook process
    ends without waiting for it."""
    pool = ThreadPoolExecutor(1, thread_name_prefix="connector")
    future = pool.submit(copy_context().run, step)
    pool.shutdown(wait=False)
    try:
        failure = future.exception(timeout=seconds)
    except TimeoutError:
        return Outcome(fault=f"no answer within {seconds:g} seconds", hung=True)
    if failure is not None:
        return Outcome(fault=type(failure).__name__, detail=redact(str(failure), mode="standard"))
    return Outcome(future.result())
