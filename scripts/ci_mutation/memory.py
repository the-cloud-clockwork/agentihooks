import os
import resource
import sys
from collections.abc import Callable
from types import TracebackType
from typing import Any, cast

MEMORY_EXIT = 38


def is_memory_error(error: BaseException) -> bool:
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, MemoryError):
            return True
        pending.extend(part for part in (current.__cause__, current.__context__) if part is not None)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(cast(BaseExceptionGroup[BaseException], current).exceptions)
    return False


def limit_process(amount: int) -> None:
    if amount <= 0:
        raise ValueError("Memory allowance must be positive")
    existing = resource.getrlimit(resource.RLIMIT_AS)
    allowed = min(part for part in (amount, *existing) if part != resource.RLIM_INFINITY)
    previous = sys.excepthook

    def uncaught(kind: type[BaseException], value: BaseException, traceback: TracebackType | None) -> None:
        if is_memory_error(value):
            os._exit(MEMORY_EXIT)
        previous(kind, value, traceback)

    sys.excepthook = uncaught
    resource.setrlimit(resource.RLIMIT_AS, (allowed, allowed))


class MemoryFailures:
    def __init__(self) -> None:
        import pytest

        pytest.hookimpl(tryfirst=True)(type(self).report)
        vars(self).update(
            pytest_runtest_makereport=self.report,
            pytest_exception_interact=self.report,
            pytest_internalerror=self.end,
        )

    @staticmethod
    def end(excinfo: Any) -> None:
        if excinfo is not None and is_memory_error(excinfo.value):
            os._exit(MEMORY_EXIT)

    def report(self, call: Any) -> None:
        self.end(call.excinfo)


def watch_memory_errors(execute_pytest: Callable[..., int]) -> Callable[..., int]:
    def execute(runner: Any, params: list[str], **kwargs: Any) -> int:
        kwargs["plugins"] = [*kwargs.get("plugins", []), MemoryFailures()]
        return execute_pytest(runner, params, **kwargs)

    return execute
