import json
import sys
import threading
from collections import defaultdict
from collections.abc import Callable, Iterator
from functools import partial
from time import perf_counter
from types import CodeType, FrameType
from typing import Any, NamedTuple

CALL_LIMIT = 15_000
TOP_FUNCTIONS = 10
TOP_CALLERS = 3
LINE_LIMIT = 8000
LISTS = ("top_cumulative", "top_own")
STEP_START = "(start)"

Function = CodeType | str
Edge = tuple[Function | None, Function]


class Cost(NamedTuple):
    calls: int = 0
    own_s: float = 0.0
    cumulative_s: float = 0.0

    def plus(self, calls: int, own_s: float, cumulative_s: float) -> "Cost":
        return Cost(self.calls + calls, self.own_s + own_s, self.cumulative_s + cumulative_s)


class ThreadCalls:
    __slots__ = ("edges", "open", "stack")

    def __init__(self) -> None:
        self.edges: dict[Edge, list[Any]] = {}
        self.stack: list[list[Any]] = []
        self.open: dict[Function, int] = {}

    def enter(self, function: Function, now: float) -> None:
        self.open[function] = self.open.get(function, 0) + 1
        self.stack.append([function, now, 0.0])

    def leave(self, now: float) -> None:
        function, started, inner = self.stack.pop()
        spent = now - started
        caller = None
        if self.stack:
            above = self.stack[-1]
            above[2] += spent
            caller = above[0]
        cost = self.edges.get((caller, function))
        if cost is None:
            cost = self.edges[(caller, function)] = [0, 0.0, 0.0]
        cost[0] += 1
        cost[1] += spent - inner
        still_open = self.open[function] = self.open[function] - 1
        if not still_open:
            cost[2] += spent

    def costs(self, now: float) -> Iterator[tuple[Edge, int, float, float]]:
        """Yield the cost of every finished call and of those open at ``now``, from copies: the thread may still run."""
        finished = [(edge, *cost) for edge, cost in list(self.edges.items())]
        stack = [tuple(call) for call in list(self.stack)]
        yield from finished
        callers = [None, *(function for function, _, _ in stack)]
        below = 0.0
        for depth in reversed(range(len(stack))):
            function, started, inner = stack[depth]
            spent = max(0.0, now - started)
            outermost = function not in callers[: depth + 1]
            yield (callers[depth], function), 1, max(0.0, spent - inner - below), spent if outermost else 0.0
            below = spent


class StepProfile:
    """Measures the calling thread and the threads it starts, since ``cProfile`` records every thread of the process."""

    def __init__(self) -> None:
        self.calls = 0
        self.started = perf_counter()
        self.ended: float | None = None
        self.cut_after_s: float | None = None
        self.threads: list[ThreadCalls] = []

    def run(self, function: Callable[..., Any], *args: Any) -> Any:
        if self.ended is not None:
            return function(*args)
        previous = sys.getprofile()
        sys.setprofile(self._hook())
        try:
            return function(*args)
        finally:
            sys.setprofile(previous)

    def _hook(self) -> Callable[[FrameType, str, Any], None]:
        thread = ThreadCalls()
        self.threads.append(thread)
        enter, leave, stack = thread.enter, thread.leave, thread.stack
        start = threading.Thread.start.__code__

        def hook(frame: FrameType, event: str, arg: Any) -> None:
            if self.ended is not None:
                sys.setprofile(None)
            elif event == "call" or event == "c_call":
                if arg is sys.setprofile:
                    return
                self.calls += 1
                if self.calls > CALL_LIMIT:
                    self._cut()
                    return
                function = frame.f_code if event == "call" else arg.__qualname__
                if function is start:
                    self._follow(frame.f_locals["self"])
                enter(function, perf_counter())
            elif stack:
                leave(perf_counter())

        return hook

    def _follow(self, thread: threading.Thread) -> None:
        thread.run = partial(self.run, thread.run)  # type: ignore[method-assign]

    def _cut(self) -> None:
        self.ended = perf_counter()
        self.cut_after_s = self.ended - self.started
        sys.setprofile(None)

    def record(self) -> dict[str, Any]:
        """End the measuring and return the fields of the profile line; a call still open counts up to now."""
        if self.ended is None:
            self.ended = perf_counter()
        edges: dict[Edge, Cost] = defaultdict(Cost)
        for thread in list(self.threads):
            for edge, calls, own_s, cumulative_s in thread.costs(self.ended):
                edges[edge] = edges[edge].plus(calls, own_s, cumulative_s)
        record: dict[str, Any] = dict(zip(LISTS, _top(edges), strict=True))
        if self.cut_after_s is not None:
            record["cut_after_s"] = self.cut_after_s
        return record


def fitted(record: dict[str, Any]) -> str:
    """Return ``record`` as JSON of at most ``LINE_LIMIT`` characters, dropping the last functions of its lists."""
    while len(line := json.dumps(record)) > LINE_LIMIT and any(record[name] for name in LISTS):
        max((record[name] for name in LISTS), key=len).pop()
    return line


def _top(edges: dict[Edge, Cost]) -> tuple[list[str], list[str]]:
    functions: dict[Function, Cost] = defaultdict(Cost)
    callers: dict[Function, list[tuple[Function | None, Cost]]] = defaultdict(list)
    for (caller, function), cost in edges.items():
        functions[function] = functions[function].plus(*cost)
        callers[function].append((caller, cost))

    def lines(seconds: Callable[[Cost], float]) -> list[str]:
        slowest = sorted(functions, key=lambda function: seconds(functions[function]), reverse=True)
        return [_line(function, functions[function], callers[function]) for function in slowest[:TOP_FUNCTIONS]]

    return lines(lambda cost: cost.cumulative_s), lines(lambda cost: cost.own_s)


def _line(function: Function, cost: Cost, callers: list[tuple[Function | None, Cost]]) -> str:
    slowest = sorted(callers, key=lambda caller: caller[1].cumulative_s, reverse=True)[:TOP_CALLERS]
    named = "; ".join(f"{_where(caller)} calls={paid.calls} s={paid.cumulative_s:.4f}" for caller, paid in slowest)
    total = f"calls={cost.calls} own_s={cost.own_s:.4f} cumulative_s={cost.cumulative_s:.4f}"
    return f"{_where(function)} {total} callers: {named}"


def _where(function: Function | None) -> str:
    if function is None:
        return STEP_START
    if isinstance(function, str):
        return f"~({function})"
    roots = [f"{root.rstrip('/')}/" for root in sys.path if root]
    root = max((root for root in roots if function.co_filename.startswith(root)), key=len, default="")
    path = function.co_filename.removeprefix(root)
    return f"{path}:{function.co_firstlineno}({function.co_name})"
