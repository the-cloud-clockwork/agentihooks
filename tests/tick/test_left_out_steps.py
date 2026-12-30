"""A pass that leaves out one of the watched steps writes one log line with the step and the reason of its record."""

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Event, Thread
from typing import Any

import pytest

from scripts.swarm import timing
from scripts.tick import engine, pool
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context
from scripts.tick.steps.tasks import WriteStep
from tests.tick.test_engine_records import Store, View
from tests.tick.test_engine_records import recording as shared_recording

pytestmark = pytest.mark.unit
SWARM = "left-out-steps"
WATCHED = ("stall watch", "live agents", "snapshot job", "quiet pass")


def named(name: str, call: Any = lambda tick, get: []) -> WriteStep:
    step = WriteStep("size pass", "planted", call)
    step.name = name
    return step


def context() -> Context:
    return Context(View(), Deadline.after(60.0))


@contextmanager
def recording(store: Store) -> Iterator[dict[str, Any]]:
    with shared_recording(store) as current, timing.tick(SWARM, store):
        yield current


def left_out(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    return [line for line in lines if line["event"] == "swarm_tick_step_left_out"]


@pytest.mark.feature("pass-time-told")
def test_a_pass_past_its_lane_names_each_watch_it_left_out_and_no_other_step(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = Store()
    with recording(store), pool.running(critical_s=0.0):
        engine.run_group("planted", context(), [named(name) for name in (*WATCHED, "size pass")])
    rows = {row["step"]: row for key, row in store.redis.rows if key == store.key(SWARM, "tick:records")}
    assert left_out(capsys) == [
        {
            "event": "swarm_tick_step_left_out",
            "slug": SWARM,
            "pass_id": "p1",
            "step": name,
            "reason": "skipped",
            "lane": "tick",
            "ready_s": rows[name]["ready_s"],
        }
        for name in WATCHED
    ]


@pytest.mark.feature("pass-time-told")
def test_a_watch_that_ran_writes_no_line(capsys: pytest.CaptureFixture[str]) -> None:
    with recording(Store()):
        engine.run_group("planted", context(), [named(name) for name in WATCHED])
    assert left_out(capsys) == []


@pytest.mark.feature("lab-private-test-fixtures")
def test_a_foreign_swarm_watch_does_not_hold_this_tests_watch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    release = Event()
    foreign = Thread(target=release.wait)
    foreign.start()
    monkeypatch.setitem(engine._RUNNING, ("sw", "stall watch"), foreign)
    try:
        with recording(Store()):
            engine.run_group("planted", context(), [named("stall watch")])
        assert left_out(capsys) == []
    finally:
        release.set()
        foreign.join(10)


@pytest.mark.feature("pass-time-told")
def test_a_watch_whose_gate_is_shut_reads_rested(capsys: pytest.CaptureFixture[str]) -> None:
    with recording(Store()):
        engine.run_graph([named("quiet pass")], context(), gate=lambda step, seen: False)
    assert [(line["step"], line["reason"]) for line in left_out(capsys)] == [("quiet pass", "rested")]


@pytest.mark.feature("pass-time-told")
def test_a_watch_cut_at_its_lane_end_reads_cut(capsys: pytest.CaptureFixture[str]) -> None:
    slow = named("stall watch", lambda tick, get: time.sleep(1.0) or [])
    try:
        with recording(Store()), pool.running(critical_s=0.2, reserves={}):
            engine.run_group("planted", context(), [slow])
        assert [(line["step"], line["reason"]) for line in left_out(capsys)] == [("stall watch", "cut")]
    finally:
        engine._RUNNING[(SWARM, "stall watch")].join(10)


@pytest.mark.feature("lab-private-test-fixtures")
def test_a_cut_watch_does_not_hold_the_next_test(capsys: pytest.CaptureFixture[str]) -> None:
    try:
        test_a_watch_cut_at_its_lane_end_reads_cut(capsys)
        test_a_watch_that_ran_writes_no_line(capsys)
    finally:
        engine._RUNNING[(SWARM, "stall watch")].join(10)


@pytest.mark.feature("pass-time-told")
def test_a_watch_whose_earlier_run_still_works_reads_held(capsys: pytest.CaptureFixture[str]) -> None:
    release = Event()
    step = named("snapshot job", lambda tick, get: release.wait(30) and [])
    step.floor_s = 0.05
    try:
        with recording(Store()):
            engine.run_group("planted", context(), [step])
            assert left_out(capsys) == []
            engine.run_group("planted", context(), [step])
    finally:
        release.set()
        engine._RUNNING[(SWARM, "snapshot job")].join(30)
    assert [(line["step"], line["reason"]) for line in left_out(capsys)] == [("snapshot job", "held")]


@pytest.mark.feature("pass-time-told")
def test_the_watched_names_are_registered_steps() -> None:
    from importlib import import_module

    from scripts.tick import catalogue, registry

    for module in catalogue.step_modules():
        import_module(module)
    assert engine.WATCHED == set(WATCHED)
    assert engine.WATCHED <= {step.name for step in registry.steps()}
