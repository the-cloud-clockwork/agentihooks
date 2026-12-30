import cProfile
import json
import os
import pstats
import resource
import sys
import time
import traceback
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4

from scripts.inbox import store_calls
from scripts.swarm import tick_stop
from scripts.tick import metrics as tick_metrics

HISTORY_LIMIT = 50000
ABANDONED = "abandoned"
PROFILE_STEPS_ENV = "AGENTIHOOKS_TICK_PROFILE_STEPS"
PROFILE_TOP_N = 25
PASS: ContextVar[dict[str, Any] | None] = ContextVar("tick_pass", default=None)
STORE: ContextVar[Any] = ContextVar("tick_store", default=None)
SWARM: ContextVar[str | None] = ContextVar("tick_swarm", default=None)
BEFORE_STEP = ContextVar("tick_before_step", default=None)
ON_FAILURE: ContextVar[Callable[[str, BaseException], None] | None] = ContextVar("tick_failure", default=None)
AGENT = ContextVar("tick_agent", default=None)
ROOT = Path(__file__).resolve().parents[2]
PACKAGES = ("scripts", "hooks", "tests")


def raised_at(exc: BaseException) -> str:
    here = []
    for frame in traceback.extract_tb(exc.__traceback__):
        path = Path(frame.filename).resolve()
        relative = path.relative_to(ROOT) if path.is_relative_to(ROOT) else None
        if relative and relative.parts[0] in PACKAGES:
            here.append(f"{relative.as_posix()}:{frame.lineno} {frame.name}")
    return here[-1] if here else ""


ENDED_STEP = "ended_step"
WHOLE_PASS = "run_tick"
BUS_RUNNERS = {
    ("scripts.events.nats", "run"),
    ("scripts.events.nats", "_run"),
    ("scripts.inbox.records", "_run"),
    ("scripts.inbox.hook_records", "_run"),
}


def _call(exc: BaseException) -> str:
    """The repository line ``exc`` came from, past the bus loop's wrappers, and the library function called there."""
    frames = list(traceback.walk_tb(exc.__traceback__))
    names = [str(frame.f_globals.get("__name__", "")) for frame, _ in frames]
    own = [
        at
        for at, (frame, _) in enumerate(frames)
        if names[at].partition(".")[0] in PACKAGES and (names[at], frame.f_code.co_name) not in BUS_RUNNERS
    ]
    if not own:
        return ""
    frame, line = frames[own[-1]]
    path = Path(frame.f_code.co_filename).resolve()
    where = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name
    outside = (*PACKAGES, *sys.stdlib_module_names)
    waited = [at for at in range(own[-1] + 1, len(frames)) if names[at].partition(".")[0] not in outside]
    asked = f", waiting on {names[waited[0]]}.{frames[waited[0]][0].f_code.co_qualname}" if waited else ""
    return f"{where}:{line} {frame.f_code.co_name}{asked}"


def ended_by(exc: BaseException) -> dict[str, str]:
    """The step that ``exc`` ended, empty outside any, and the call it came from, read at its deepest cause that names
    one."""
    call, error, seen = "", exc, set[int]()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        call, error = _call(error) or call, error.__cause__
    return {"step": vars(exc).get(ENDED_STEP, ""), "call": call}


def emit(stream, line: str) -> None:
    stream.write(line + "\n")
    stream.flush()


@contextmanager
def tick(slug: str, store: Any = None) -> Iterator[None]:
    token = SWARM.set(slug)
    recording = STORE.set(store)
    try:
        yield
    finally:
        STORE.reset(recording)
        SWARM.reset(token)


@contextmanager
def acting(name: str) -> Iterator[None]:
    token = AGENT.set(name)
    try:
        yield
    finally:
        AGENT.reset(token)


@dataclass
class FailureScope:
    """A failure callback that answers through the callback before it once its scope has closed."""

    callback: Callable[[str, BaseException], None]
    previous: Callable[[str, BaseException], None] | None
    open: bool = True

    def __call__(self, step: str, error: BaseException) -> None:
        """Hand the failed ``step`` and its ``error`` to the callback while open, else to the one before it."""
        if self.open:
            self.callback(step, error)
        elif self.previous is not None:
            self.previous(step, error)


@contextmanager
def on_failure(callback: Callable[[str, BaseException], None]) -> Generator[None, None, None]:
    """Route failed steps to ``callback`` until the block ends, in its context and every context copied from it.

    The block may end on another context, which cannot reset this one's value: the callback then retires in every
    context that saw it, each falling back to the callback it had before. A new scope skips the closed scopes its
    context still holds, so a context that runs many blocks keeps one scope over its last open callback."""
    previous = ON_FAILURE.get()
    while isinstance(previous, FailureScope) and not previous.open:
        previous = previous.previous
    scope = FailureScope(callback, previous)
    token = ON_FAILURE.set(scope)
    try:
        yield
    finally:
        scope.open = False
        with suppress(ValueError):
            ON_FAILURE.reset(token)


def append_record(store: Any, slug: str, stream: str, record: dict[str, Any]) -> None:
    from scripts.storage.errors import StoreError

    try:
        store.redis.xadd(
            store.key(slug, stream), {"record": json.dumps(record)}, maxlen=HISTORY_LIMIT, approximate=False
        )
    except StoreError:
        emit(sys.stderr, json.dumps({"event": "swarm_tick_record_failed", "slug": slug, "stream": stream}))


WALLS = "tick:walls:"
WINDOW = 60


class Nested:
    """The records of the timed calls inside a step of swarm ``slug``, kept until the step stores them with its own."""

    def __init__(self, slug: str) -> None:
        self.slug = slug
        self._rows: list[dict[str, Any]] | None = []
        self._lock = Lock()

    def keep(self, slug: str, rows: list[dict[str, Any]]) -> bool:
        """Take ``rows`` unless they are of another swarm or the step has stored its records already."""
        with self._lock:
            if self._rows is None or slug != self.slug:
                return False
            self._rows += rows
            return True

    def close(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._rows
            self._rows = None
        return rows or []


NESTED: ContextVar[Nested | None] = ContextVar("tick_nested_records", default=None)


@contextmanager
def _nesting(nested: Nested) -> Generator[None, None, None]:
    token = NESTED.set(nested)
    try:
        yield
    finally:
        NESTED.reset(token)


def append_step(store: Any, slug: str, record: dict[str, Any], nested: Sequence[dict[str, Any]] = ()) -> None:
    """Append the ``nested`` records and a step ``record`` to the steps stream and, for a budgeted step, push its wall
    to the step's window of the last ``WINDOW`` walls, all in one pipeline."""
    budgeted = "budget_s" in record and "wall_s" in record
    if not budgeted and not nested:
        append_record(store, slug, "tick:steps", record)
        return
    from scripts.storage.errors import StoreError

    walls = store.key(slug, WALLS + record["step"])
    try:
        pipe = store.redis.pipeline(transaction=False)
        for row in (*nested, record):
            pipe.xadd(
                store.key(slug, "tick:steps"), {"record": json.dumps(row)}, maxlen=HISTORY_LIMIT, approximate=False
            )
        if budgeted:
            pipe.lpush(walls, repr(record["wall_s"]))
            pipe.ltrim(walls, 0, WINDOW - 1)
        pipe.execute()
    except StoreError:
        emit(sys.stderr, json.dumps({"event": "swarm_tick_record_failed", "slug": slug, "stream": "tick:steps"}))


STEP_RAN = "tick:step-ran"


def step_ends(store: Any, slug: str) -> dict[str, float]:
    """Return the end time of each step's last ok or failed run for swarm ``slug``, empty when Redis fails."""
    from scripts.storage.errors import StoreError

    try:
        found = store.redis.hgetall(store.key(slug, STEP_RAN))
    except StoreError:
        return {}
    return {name: float(ended) for name, ended in found.items()}


def step_ended(store: Any, slug: str, name: str, ended: float) -> None:
    """Record ``ended`` as the end time of step ``name``'s last run for swarm ``slug``."""
    from scripts.storage.errors import StoreError

    try:
        store.redis.hset(store.key(slug, STEP_RAN), name, repr(ended))
    except StoreError:
        emit(sys.stderr, json.dumps({"event": "swarm_tick_record_failed", "slug": slug, "stream": STEP_RAN}))


def failed(record: dict[str, Any], exc: BaseException) -> None:
    """Mark the pass ``record`` as ended by ``exc``; its error text, the step it ended and the call that step waited for
    are kept as a pass error, never on the pass row."""
    ended = ended_by(exc)
    record.update(outcome="error", error=f"{type(exc).__qualname__}: {exc}", call=ended["call"])
    record["step"] = ended["step"] or WHOLE_PASS


def pass_failed(exc: BaseException) -> None:
    """Mark the running pass, if one is recorded, as ended by ``exc``."""
    if (record := PASS.get()) is not None:
        failed(record, exc)


@contextmanager
def pass_record(store: Any, slug: str) -> Generator[None, None, None]:
    if store is None:
        yield
        return
    started = time.perf_counter()
    record: dict[str, Any] = {
        "pass_id": uuid4().hex,
        "start_ms": time.time_ns() // 1000000,
        "failed_steps": [],
        "outcome": "success",
    }
    token = PASS.set(record)
    try:
        yield
    except tick_stop.Stopped:
        record["outcome"] = "stopped"
        raise
    except BaseException as exc:
        failed(record, exc)
        raise
    finally:
        try:
            failure = {key: record.pop(key) for key in ("error", "step", "call") if key in record}
            record.update(end_ms=time.time_ns() // 1000000, wall_s=time.perf_counter() - started)
            tick_metrics.pass_finished(slug, record)
            finish_pass(store, slug, record)
            if failure:
                failure["error"] = failure["error"][:PASS_ERROR_CHARS]
                entry = {"pass_id": record["pass_id"], "end_ms": record["end_ms"], **failure}
                emit(sys.stderr, json.dumps({"event": "swarm_tick_pass_failed", "slug": slug, **entry}))
                pass_error(store, slug, entry)
        finally:
            PASS.reset(token)


def finish_pass(store: Any, slug: str, record: dict[str, Any]) -> None:
    from scripts.storage.errors import StoreError

    try:
        record["agent_count"] = sum(agent.state != "finished" for agent in store.agents(slug))
        append_record(store, slug, "tick:passes", record)
    except StoreError:
        emit(sys.stderr, json.dumps({"event": "swarm_tick_record_failed", "slug": slug, "stream": "tick:passes"}))


PASS_ERRORS = "tick:pass-errors"
PASS_ERRORS_KEPT = 200
PASS_ERROR_CHARS = 2000


def pass_error(store: Any, slug: str, entry: dict[str, Any]) -> None:
    """Push ``entry`` onto the swarm's pass errors, newest first, keeping the newest ``PASS_ERRORS_KEPT``."""
    from scripts.storage.errors import StoreError

    key = store.key(slug, PASS_ERRORS)
    try:
        store.redis.lpush(key, json.dumps(entry))
        store.redis.ltrim(key, 0, PASS_ERRORS_KEPT - 1)
    except StoreError:
        emit(sys.stderr, json.dumps({"event": "swarm_tick_record_failed", "slug": slug, "stream": PASS_ERRORS}))


def pass_errors(store: Any, slug: str) -> list[dict[str, Any]]:
    """Return the swarm's kept pass errors, newest first, empty when Redis fails."""
    from scripts.storage.errors import StoreError

    try:
        rows = store.redis.lrange(store.key(slug, PASS_ERRORS), 0, -1)
    except StoreError:
        return []
    return [json.loads(row) for row in rows]


def _store_fields(requests: store_calls.Count) -> dict[str, Any]:
    fields: dict[str, Any] = {"store_calls": requests.calls, "store_s": requests.seconds}
    parts = {
        part: {"calls": calls, "seconds": seconds}
        for part, (seconds, calls) in requests.parts.copy().items()
        if part.startswith("exits:")
    }
    if parts:
        parts.update(
            {
                part: {"calls": calls, "seconds": seconds}
                for part, (seconds, calls) in requests.parts.copy().items()
                if part.startswith("inbox:")
            }
        )
        fields.update(store_parts=parts, store_in_row=requests.in_row, store_in_row_s=requests.in_row_s)
    if requests.functions:
        fields.update(
            store_functions={
                function: {"calls": calls, "seconds": seconds}
                for function, (seconds, calls) in requests.functions.copy().items()
            },
            store_slowest={"function": requests.slowest[0], "milliseconds": requests.slowest[1] * 1000},
        )
    return fields


@contextmanager
def step(name: str, report: bool = True) -> Iterator[dict[str, Any] | None]:
    slug = SWARM.get()
    if slug is None:
        yield
        return
    started = time.monotonic()
    own = resource.getrusage(resource.RUSAGE_THREAD)
    child = resource.getrusage(resource.RUSAGE_CHILDREN)
    record: dict[str, Any] = {
        "event": "swarm_tick_step",
        "phase": "started",
        "pid": os.getpid(),
        "slug": slug,
        "step": name,
        "started": started,
    }
    if (current := PASS.get()) is not None:
        record["pass_id"] = current["pass_id"]
    if (agent := AGENT.get()) is not None:
        record["agent"] = agent
    emit(sys.stderr, json.dumps(record))
    outcome = "success"
    requests = store_calls.Count(store_calls.CURRENT.get(), trace=name in {"long waits", "seat crons"})
    around, nested = NESTED.get(), Nested(slug)
    try:
        with store_calls.into(requests), _nesting(nested):
            yield record
    except tick_stop.Stopped:
        outcome = "stopped"
        raise
    except BaseException as exc:
        if report:
            vars(exc).setdefault(ENDED_STEP, name)
        waits = getattr(exc, "waiting", None)
        outcome = "waiting" if callable(waits) and waits() else "error"
        record.update(error=f"{type(exc).__module__}.{type(exc).__qualname__}", raised_at=raised_at(exc))
        record.update(getattr(exc, "step_fields", dict)())
        if outcome == "error" and report and (record_failure := ON_FAILURE.get()):
            record_failure(name, exc)
        raise
    finally:
        ended = time.monotonic()
        own_end = resource.getrusage(resource.RUSAGE_THREAD)
        child_end = resource.getrusage(resource.RUSAGE_CHILDREN)
        outcome = record.get("outcome", outcome)
        record.update(
            phase="finished",
            outcome=outcome,
            wall_s=ended - started,
            own_cpu_s=(own_end.ru_utime - own.ru_utime) + (own_end.ru_stime - own.ru_stime),
            reaped_child_cpu_s=(child_end.ru_utime - child.ru_utime) + (child_end.ru_stime - child.ru_stime),
        )
        if requests.calls:
            record.update(_store_fields(requests))
        emit(sys.stderr, json.dumps(record))
        tick_metrics.step_finished(slug, record)
        if outcome not in ("success", "waiting", ABANDONED) and (current := PASS.get()) is not None:
            current["failed_steps"].append(name)
        if (store := STORE.get()) is not None:
            rows = nested.close()
            if around is None or not around.keep(slug, [*rows, record]):
                append_step(store, slug, record, rows)
        tick_stop.progressed()


def keep() -> None:
    before = BEFORE_STEP.get()
    if before is not None:
        before()


def named(function: Callable) -> str:
    return f"{function.__module__}.{function.__qualname__}"


def call(function: Callable, *args, **kwargs) -> Any:
    keep()
    with step(named(function)):
        return function(*args, **kwargs)


def within(
    budget_s: float,
    function: Callable[..., Any],
    *args: Any,
    lane: str | None = None,
    name: str | None = None,
    on_end: Callable[[], bool] | None = None,
) -> Any:
    """Run ``function`` as a timed step recorded as ``name``, else as the function's own name, whose record carries
    ``budget_s``, its ``lane`` when given, and reads late when it overruns; ``on_end`` is called once as the run
    ends and returns whether the run was already given up at its budget, which makes the record read abandoned.
    Profiles the run with :mod:`cProfile` when ``name`` is listed in ``AGENTIHOOKS_TICK_PROFILE_STEPS``."""
    keep()
    step_name = name or named(function)
    with step(step_name) as record:
        if record is not None:
            record["budget_s"] = budget_s
            if lane is not None:
                record["lane"] = lane
        started = time.monotonic()
        try:
            if step_name in _profiled_steps():
                result = _profile_call(step_name, function, args)
            else:
                result = function(*args)
        finally:
            if on_end is not None and on_end() and record is not None:
                record["outcome"] = ABANDONED
        if record is not None:
            record["late"] = time.monotonic() - started > budget_s
        return result


def _profiled_steps() -> frozenset[str]:
    """Return the step names named in ``AGENTIHOOKS_TICK_PROFILE_STEPS``, comma separated, empty when unset."""
    raw = os.environ.get(PROFILE_STEPS_ENV, "")
    return frozenset(name.strip() for name in raw.split(",") if name.strip())


def _profile_call(step_name: str, function: Callable[..., Any], args: tuple[Any, ...]) -> Any:
    """Run ``function(*args)`` under :class:`cProfile.Profile` and emit one ``swarm_tick_step_profile`` line naming
    ``step_name``, the run's wall time and its top functions by cumulative and by own time, then return its
    result."""
    profiler = cProfile.Profile()
    started = time.perf_counter()
    try:
        profiler.enable()
        return function(*args)
    finally:
        profiler.disable()
        record: dict[str, Any] = {
            "event": "swarm_tick_step_profile",
            "step": step_name,
            "wall_s": time.perf_counter() - started,
            "top_cumulative": _top_functions(profiler, "cumulative"),
            "top_own": _top_functions(profiler, "time"),
        }
        if (current := PASS.get()) is not None:
            record["pass_id"] = current["pass_id"]
        emit(sys.stderr, json.dumps(record))


def _top_functions(profiler: cProfile.Profile, sort_key: str) -> list[str]:
    """Return up to ``PROFILE_TOP_N`` compact lines describing ``profiler``'s functions sorted by ``sort_key``."""
    stats = pstats.Stats(profiler)
    stats.sort_stats(sort_key)
    profile = stats.get_stats_profile()
    lines: list[str] = []
    for function_name, entry in list(profile.func_profiles.items())[:PROFILE_TOP_N]:
        where = f"{entry.file_name}:{entry.line_number}({function_name})"
        lines.append(f"{where} calls={entry.ncalls} own_s={entry.tottime:.4f} cumulative_s={entry.cumtime:.4f}")
    return lines


def timed(function: Callable, *args, **kwargs) -> Any:
    with step(named(function), report=False):
        return function(*args, **kwargs)


def instrument_tick(function: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(function)
    def wrapped(store: Any, slug: str, *args: Any, **kwargs: Any) -> Any:
        from scripts.swarm.store import RedisStore

        recording = store if isinstance(store, RedisStore) else None
        with tick(slug, recording), pass_record(recording, slug), step(function.__name__):
            return function(store, slug, *args, **kwargs)

    return wrapped
