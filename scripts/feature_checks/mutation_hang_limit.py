"""Live check of the limits of a mutant that hangs: it is ended by the seconds of the test it runs, a test that waits is
left alone, and its retry is limited by the tests it still runs. The installed limits are played without a mutant."""

import importlib.util
import signal
from types import ModuleType, SimpleNamespace
from typing import Any

from scripts.feature_checks import loaded_modules

SECONDS = {"short": 1.0, "long": 10.0, "killer": 100.0}
MULTIPLIER, CONSTANT = 15, 1
RETRY = 130.0


def _nothing(_self: object, **_given: object) -> None:
    return None


def limits() -> Any:
    """A private copy of the installed limits, loaded without the mutation engine a session does not have."""
    spec = importlib.util.find_spec("scripts.ci_mutation.timeouts")
    assert spec is not None and spec.loader is not None
    absent = ("mutmut", "mutmut.mutation", "mutmut.mutation.data", "scripts.ci_mutation.killers")
    engine: dict[str, Any] = {name: ModuleType(name) for name in absent}
    mutants = type("Mutants", (), {"register_pid": _nothing, "register_result": _nothing, "stop_children": _nothing})
    engine["mutmut.mutation.data"].SourceFileMutationData = mutants
    engine["scripts.ci_mutation.killers"].KillMemory = object
    found = importlib.util.module_from_spec(spec)
    with loaded_modules.lent(engine):
        spec.loader.exec_module(found)
    return found


def _engine() -> Any:
    config = SimpleNamespace(timeout_multiplier=MULTIPLIER, timeout_constant=CONSTANT)
    return SimpleNamespace(
        mutmut=SimpleNamespace(
            duration_by_test=SECONDS, tests_by_mangled_function_name={"function": ["killer", "short"]}
        ),
        Config=SimpleNamespace(get=lambda: config),
    )


def _ended_at(test: str, *readings: float) -> float | None:
    """The processor seconds at which the watch ended a mutant that runs the test, or None when it ended none."""
    found, read = limits(), list(readings)
    spent = [0.0]
    ended: list[tuple[int, float]] = []

    def used(_pid: int) -> float | None:
        if not read:
            return None
        spent[0] = read.pop(0)
        return spent[0]

    def end(_pid: int, sent: int) -> None:
        ended.append((sent, spent[0]))

    found.used_seconds = used
    found.time = SimpleNamespace(sleep=_nothing)
    found.os = SimpleNamespace(times=lambda: (0.0,) * 5, pidfd_open=int, close=_nothing)
    found.signal = SimpleNamespace(SIGXCPU=signal.SIGXCPU, pidfd_send_signal=end)
    watch = found.SpinWatch(_engine())
    watch.note(test)
    watch.end_when_spinning(1, watch.page)
    return ended[0][1] if [sent for sent, _ in ended] == [signal.SIGXCPU] else None


def _retry_limit() -> float | None:
    """The seconds a mutant whose slow killer hung may take when it runs again without that killer."""
    found, engine = limits(), _engine()
    given: list[float] = []
    retries: list[int] = []

    def limited(*, pid: int, timeout_s: float) -> None:
        given.append(timeout_s)

    def ended(status: int) -> int:
        return status

    def killer(_name: str) -> str:
        return "killer"

    def function(_name: str) -> str:
        return "function"

    found.used_seconds = _nothing
    engine.os = SimpleNamespace(waitstatus_to_exitcode=ended, fork=lambda: 2, retries=retries)
    engine.status_by_exit_code = {36: "timeout"}
    engine.mangled_name_from_mutant_name = function
    engine.register_timeout = limited
    engine.PytestRunner = type("PytestRunner", (), {"execute_pytest": None})
    memory = SimpleNamespace(killer=killer)
    with found.retry_timeouts(engine, memory, 0, None, None) as retry:
        found.SourceFileMutationData().register_pid(pid=1, key="mutant")
        retry(1, 36)
    return given[0] if given else None


def held() -> bool:
    ends = _ended_at("short", 29.0, 31.0, 500.0), _ended_at("long", 31.0, 149.0, 151.0, 1500.0)
    return ends == (31.0, 151.0) and _ended_at("long", 0.1, 0.1) is None and _retry_limit() == RETRY
