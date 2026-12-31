import json
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import CodeType, FrameType
from typing import Any

import pytest

from scripts.swarm import timing

pytestmark = pytest.mark.unit

STEP = "collect acks"
COST_LIMIT = 1.77


def _leaf(value: int) -> int:
    return value + 1


def _beside() -> int:
    return _leaf(1)


def _handed(value: int) -> int:
    time.sleep(0.005)
    return _leaf(value)


def _first_caller(count: int) -> None:
    for value in range(count):
        _leaf(value)


def _second_caller() -> None:
    _leaf(1)
    time.sleep(0.02)


def _step() -> str:
    _first_caller(3)
    _second_caller()
    return "done"


def _profiles(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    return [row for row in rows if row["event"] == "swarm_tick_step_profile"]


def _profile(capsys: pytest.CaptureFixture[str], function: Callable[..., Any], *args: Any) -> dict[str, Any]:
    with timing.tick("sw"):
        timing.within(60.0, function, *args, name=STEP)
    (profile,) = _profiles(capsys)
    return profile


def _line(profile: dict[str, Any], name: str) -> str:
    return next(line for line in profile["top_cumulative"] if f"({name}) calls=" in line.split(" callers: ")[0])


@contextmanager
def _busy_thread() -> Iterator[None]:
    stop, running = threading.Event(), threading.Event()

    def work() -> None:
        while not stop.is_set():
            _beside()
            running.set()

    thread = threading.Thread(target=work)
    thread.start()
    running.wait(10)
    try:
        yield
    finally:
        stop.set()
        thread.join()


def _plainly_profiled(function: Callable[..., Any], *args: Any) -> None:
    stack: list[tuple[CodeType, float]] = []
    spent: dict[CodeType, tuple[int, float]] = {}

    def hook(frame: FrameType, event: str, _arg: Any) -> None:
        if event == "call":
            stack.append((frame.f_code, time.perf_counter()))
        elif event == "return" and stack:
            code, started = stack.pop()
            calls, seconds = spent.get(code, (0, 0.0))
            spent[code] = (calls + 1, seconds + time.perf_counter() - started)

    before = sys.getprofile()
    sys.setprofile(hook)
    try:
        function(*args)
    finally:
        sys.setprofile(before)


@pytest.fixture(autouse=True)
def _listed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(timing.PROFILE_STEPS_ENV, STEP)


@pytest.mark.feature("tick-step-profile-own-threads")
def test_a_thread_busy_beside_the_step_does_not_appear(capsys: pytest.CaptureFixture[str]) -> None:
    with _busy_thread():
        profile = _profile(capsys, _step)
    assert "_beside" not in json.dumps(profile)
    assert " calls=4 " in _line(profile, "_leaf")


@pytest.mark.feature("tick-step-profile-own-threads")
def test_a_thread_the_step_starts_appears(capsys: pytest.CaptureFixture[str]) -> None:
    def fan_out() -> list[int]:
        with ThreadPoolExecutor(2) as workers:
            return list(workers.map(_handed, range(5)))

    with _busy_thread():
        profile = _profile(capsys, fan_out)
    lines = profile["top_cumulative"] + profile["top_own"]
    assert any("(_handed) calls=5 " in line for line in lines)
    assert "_beside" not in json.dumps(profile)


@pytest.mark.feature("tick-step-profile-own-threads")
def test_a_slow_function_names_its_callers_with_calls_and_seconds(capsys: pytest.CaptureFixture[str]) -> None:
    profile = _profile(capsys, _step)
    callers = _line(profile, "_leaf").split(" callers: ")[1]
    assert re.search(r"\(_first_caller\) calls=3 s=\d+\.\d{4}", callers)
    assert re.search(r"\(_second_caller\) calls=1 s=\d+\.\d{4}", callers)
    slow = _line(profile, "_second_caller")
    assert re.search(r"\(_step\) calls=1 s=0\.0[2-9]", slow.split(" callers: ")[1])


@pytest.mark.feature("tick-step-profile-own-threads")
def test_a_recursive_function_counts_its_seconds_once(capsys: pytest.CaptureFixture[str]) -> None:
    def down(depth: int) -> None:
        if depth:
            down(depth - 1)
        else:
            time.sleep(0.02)

    profile = _profile(capsys, down, 4)
    line = _line(profile, "down")
    assert " calls=5 " in line
    seconds = re.search(r"cumulative_s=(\d+\.\d+)", line)
    assert seconds is not None
    assert 0.02 <= float(seconds[1]) <= profile["wall_s"]


@pytest.mark.feature("tick-step-profile-own-threads")
def test_a_step_that_raises_is_still_profiled(capsys: pytest.CaptureFixture[str]) -> None:
    def fail() -> None:
        _leaf(1)
        raise ValueError("no")

    with timing.tick("sw"), pytest.raises(ValueError, match="no"):
        timing.within(60.0, fail, name=STEP)
    (profile,) = _profiles(capsys)
    assert " calls=1 " in _line(profile, "fail")


@pytest.mark.feature("tick-step-profile-own-threads")
def test_a_profile_function_set_before_the_step_is_set_again_after_a_failing_library_call(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail() -> None:
        [1].index(2)

    def before(_frame: FrameType, _event: str, _arg: Any) -> None:
        return None

    outside = sys.getprofile()
    sys.setprofile(before)
    try:
        with timing.tick("sw"), pytest.raises(ValueError, match="not in list"):
            timing.within(60.0, fail, name=STEP)
        assert sys.getprofile() is before
    finally:
        sys.setprofile(outside)
    (profile,) = _profiles(capsys)
    assert " calls=1 " in _line(profile, "list.index")


@pytest.mark.feature("tick-step-profile-own-threads")
def test_a_thread_that_outlives_the_step_counts_until_the_step_ends(capsys: pytest.CaptureFixture[str]) -> None:
    stop, started = threading.Event(), []

    def outlive() -> None:
        while not stop.is_set():
            _handed(1)

    def leave_behind() -> None:
        thread = threading.Thread(target=outlive)
        thread.start()
        started.append(thread)
        time.sleep(0.02)

    try:
        profile = _profile(capsys, leave_behind)
    finally:
        stop.set()
        started[0].join()
    seconds = re.search(r"cumulative_s=(\d+\.\d+)", _line(profile, "outlive"))
    assert seconds is not None
    assert 0 < float(seconds[1]) <= profile["wall_s"]


@pytest.mark.feature("tick-step-profile-own-threads")
def test_two_listed_steps_profile_at_the_same_time(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(timing.PROFILE_STEPS_ENV, "one,two")
    together = threading.Barrier(2, timeout=10)

    def first_only() -> None:
        _handed(1)

    def run(name: str, function: Callable[[], Any]) -> None:
        def work() -> None:
            together.wait()
            function()
            together.wait()

        timing.within(60.0, work, name=name)

    with timing.tick("sw"), ThreadPoolExecutor(2) as workers:
        for done in [workers.submit(run, "one", first_only), workers.submit(run, "two", _second_caller)]:
            done.result(20)
    profiles = {profile["step"]: json.dumps(profile) for profile in _profiles(capsys)}
    assert "(first_only)" in profiles["one"] and "(_second_caller)" not in profiles["one"]
    assert "(_second_caller)" in profiles["two"] and "(first_only)" not in profiles["two"]


@pytest.mark.feature("tick-step-profile-own-threads")
def test_measuring_ends_at_the_call_limit_and_the_line_says_when(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert "cut_after_s" not in _profile(capsys, _first_caller, 100)
    monkeypatch.setattr("scripts.tick.step_profile.CALL_LIMIT", 50)
    profile = _profile(capsys, _first_caller, 100)
    assert 0 <= profile["cut_after_s"] <= profile["wall_s"]
    assert " calls=49 " in _line(profile, "_leaf")
    assert " calls=1 " in _line(profile, "_first_caller")


@pytest.mark.feature("tick-step-profile-own-threads")
def test_the_profile_of_a_busy_step_costs_below_its_multiple_of_a_plain_profile_function(
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls, rounds = 20_000, 20

    def spent(function: Callable[[], Any]) -> float:
        started = time.thread_time()
        function()
        return time.thread_time() - started

    def profiled() -> None:
        timing.within(60.0, _first_caller, calls, name=STEP)

    costs = [(spent(profiled), spent(lambda: _plainly_profiled(_first_caller, calls))) for _ in range(rounds)]
    assert len(_profiles(capsys)) == rounds
    profile, plain = (min(cost) for cost in zip(*costs, strict=True))
    assert profile / plain < COST_LIMIT


@pytest.mark.feature("tick-step-profile-own-threads")
def test_the_line_stays_short_with_long_names(capsys: pytest.CaptureFixture[str]) -> None:
    space: dict[str, Any] = {}
    names = [f"{'long_name_' * 30}{number}" for number in range(40)]
    exec("\n".join(f"def {name}(): pass" for name in names), space)

    def many() -> None:
        for name in names:
            space[name]()

    profile = _profile(capsys, many)
    assert len(json.dumps(profile)) <= 8000
    assert profile["top_cumulative"] and profile["top_own"]
