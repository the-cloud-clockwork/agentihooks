import sys
from collections.abc import Callable
from dataclasses import replace
from itertools import count
from threading import Thread
from typing import Any

import pytest

from scripts.ci_lab import pass_times, scheduler
from scripts.storage.errors import StoreSilent
from tests.ci_lab.test_scheduler import HEAD_A, REPO, CountingRelay, Run, Stdout, plan, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab


class Seconds:
    """The clock of the step times, moved on by the steps of a test."""

    def __init__(self) -> None:
        self.now = 0.0

    def spend(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def seconds(monkeypatch: pytest.MonkeyPatch) -> Seconds:
    clock = Seconds()
    monkeypatch.setattr(pass_times, "clock", lambda: clock.now)
    return clock


def slow_lines(out: Stdout) -> list[str]:
    return [event for event in out.events if event.startswith("pass took ")]


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_serve_names_the_seconds_of_a_slow_pass_and_of_its_steps(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, seconds: Seconds
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, quiet_ms=0)
    run.push(HEAD_A)
    memory = pass_times.memory_trace
    monkeypatch.setattr(memory, "TRACE", memory.Trace(lambda: memory.Reading(1024**2, 0, 1024**2)))
    out = Stdout()
    monkeypatch.setattr(sys, "stdout", out)
    hotfixes = run.engine.ports.hotfixes

    def slow() -> frozenset[str]:
        seconds.spend(40.0)
        return hotfixes()

    monkeypatch.setattr(run.engine, "ports", replace(run.engine.ports, hotfixes=slow))
    assert scheduler.serve(run.engine, CountingRelay(out), 0.25, 1, lambda: 2.5, lambda _: None) == 0
    lines = slow_lines(out)
    assert len(lines) == 1
    assert lines[0].startswith("pass took 40.0 s: intake 40.0 s in 1; sampled peak:")
    assert "parent 1 MiB, children 0 MiB, tree 1 MiB" in lines[0]


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_the_line_orders_the_steps_by_their_seconds_and_counts_a_step_inside_its_caller(
    capsys: pytest.CaptureFixture[str], seconds: Seconds
) -> None:
    inner = pass_times.step("expand")(seconds.spend)

    @pass_times.step("release")
    def outer() -> None:
        inner(6.0)
        inner(5.0)
        seconds.spend(1.0)

    with pass_times.reported():
        pass_times.step("survey")(seconds.spend)(0.01)
        outer()
    assert capsys.readouterr().out == "pass took 12.0 s: release 12.0 s in 1, expand 11.0 s in 2\n"


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_a_quick_pass_prints_no_line(capsys: pytest.CaptureFixture[str], seconds: Seconds) -> None:
    with pass_times.reported():
        pass_times.step("intake")(seconds.spend)(pass_times.SLOW_S - 0.1)
    assert capsys.readouterr().out == ""


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_a_pass_that_ends_on_an_error_still_names_the_step_that_raised(
    capsys: pytest.CaptureFixture[str], seconds: Seconds
) -> None:
    @pass_times.step("admit")
    def silent() -> None:
        seconds.spend(30.0)
        raise StoreSilent("Timeout reading from socket")

    with pytest.raises(StoreSilent), pass_times.reported():
        silent()
    assert capsys.readouterr().out == "pass took 30.0 s: admit 30.0 s in 1\n"


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_a_step_on_another_thread_or_after_the_pass_is_not_counted(
    capsys: pytest.CaptureFixture[str], seconds: Seconds
) -> None:
    fetch = pass_times.step("fetch")(seconds.spend)
    with pass_times.reported():
        beside = Thread(target=fetch, args=(20.0,))
        beside.start()
        beside.join()
        pass_times.step("intake")(seconds.spend)(1.0)
    fetch(50.0)
    assert capsys.readouterr().out == "pass took 21.0 s: intake 1.0 s in 1; 20.0 s in no step\n"


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_the_line_names_every_part_of_collecting_a_finished_unit(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, quiet_ms=0)
    run.push(HEAD_A)
    run.tick(1000)
    [grant] = run.lease()
    run.finish(grant, "passed", {"seconds": 1.0})
    seconds = count()
    monkeypatch.setattr(pass_times, "clock", lambda: float(next(seconds)))
    with pass_times.reported():
        run.tick(1100)
    line = capsys.readouterr().out
    parts = ["uploaded", "tally", "observe unit", "unserved", "rerun", "remember", "unit record", "rerun ended"]
    assert [part for part in parts if f" {part} 1.0 s in 1" not in line] == []


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_the_line_names_every_part_of_letting_waiting_units_in_and_of_reading_their_places(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, quiet_ms=0)
    run.engine.queue.offer("worker", 1, 1000)
    run.push(HEAD_A, event="backfill")
    run.engine._reached.add((REPO, HEAD_A))
    seconds = count()
    monkeypatch.setattr(pass_times, "clock", lambda: float(next(seconds)))
    with pass_times.reported():
        run.tick(1000)
    line = capsys.readouterr().out
    free = ["order", "records", "leased slots", "offers", "own image"]
    letting_in = ["held grades", "enqueue", "queue write", "demote"]
    places = ["places", "pending names", "leased names", "checked records"]
    assert [part for part in [*free, *letting_in, *places] if f" {part} " not in line] == []


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_the_line_ends_with_the_seconds_no_step_holds(capsys: pytest.CaptureFixture[str], seconds: Seconds) -> None:
    inner = pass_times.step("start")(seconds.spend)

    @pass_times.step("release")
    def outer() -> None:
        inner(6.0)
        seconds.spend(1.0)

    with pass_times.reported():
        outer()
        seconds.spend(2.0)
        inner(3.0)
        seconds.spend(0.5)
    assert capsys.readouterr().out == "pass took 12.5 s: start 9.0 s in 2, release 7.0 s in 1; 2.5 s in no step\n"


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_every_store_read_and_print_of_a_pass_stands_in_a_named_step(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, seconds: Seconds
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, quiet_ms=0)
    run.push(HEAD_A)
    client = run.engine.client

    def slowed(call: Callable[..., Any]) -> Callable[..., Any]:
        def slow(*args: Any, **kwargs: Any) -> Any:
            seconds.spend(1.0)
            return call(*args, **kwargs)

        return slow

    for name in ("exists", "get", "hgetall", "hvals", "smembers"):
        monkeypatch.setattr(client, name, slowed(getattr(client, name)))
    out = Stdout()
    monkeypatch.setattr(out, "write", slowed(out.write))
    monkeypatch.setattr(sys, "stdout", out)
    assert scheduler.serve(run.engine, CountingRelay(out), 0.25, 1, lambda: 2.5, lambda _: None) == 0
    [line] = slow_lines(out)
    parts = ["sweep", "replay", "overtake", "loads", "retire merged", "expiry", "live", "print"]
    assert [part for part in parts if f" {part} " not in line] == []
    assert "in no step" not in line
