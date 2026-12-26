import logging
import threading
from collections.abc import Callable
from concurrent.futures import wait
from pathlib import Path

import pytest

from scripts.ci_lab import beside, contract, metrics, queue, scheduler
from scripts.ci_lab.beside import Beside
from scripts.ci_lab.objects import LocalObjects
from scripts.storage.errors import StoreSilent
from tests.ci_lab.test_scheduler import HEAD_A, Consumer, Run, fake_redis, plan, unit
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_scheduler_shadow import shadow_environ

lab = _lab
WAIT_S = 20.0


class Counts:
    """The count of finished units, which waits until released on any thread but the pass's own."""

    def __init__(self, run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
        self.released = threading.Event()
        self.on_pass: list[bool] = []
        self.tally = run.engine.queue.tally
        monkeypatch.setattr(run.engine.queue, "tally", self)

    def __call__(self, job: queue.Job) -> bool:
        on_pass = threading.current_thread() is threading.main_thread()
        self.on_pass.append(on_pass)
        assert on_pass or self.released.wait(WAIT_S)
        return self.tally(job)


def settle(thread: Beside) -> None:
    assert not wait(thread.waiting, WAIT_S).not_done


def leased(lab: Callable[..., Run], outcomes: list[str]) -> tuple[Run, Beside]:
    run, thread = lab({HEAD_A: plan({"lint": tuple(unit(number) for number in range(len(outcomes)))})}), Beside()
    run.engine.counting = thread
    run.push(HEAD_A)
    run.tick(1000)
    for grant, outcome in zip(run.lease(slots=len(outcomes)), outcomes, strict=True):
        run.finish(grant, outcome, {"seconds": 100.0})
    return run, thread


def seconds(run: Run) -> float:
    return sum(run.engine.registry.values[contract.CORE_SECONDS_TOTAL].values())


@pytest.mark.feature("lab-passed-units-counted-beside-the-pass")
def test_a_slow_count_of_passed_units_holds_no_pass_and_each_counts_once(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, thread = leased(lab, ["passed", "passed"])
    counts = Counts(run, monkeypatch)
    run.tick(1100)
    assert run.grade(HEAD_A).conclusion == "success"
    assert seconds(run) == 0.0
    counts.released.set()
    settle(thread)
    assert counts.on_pass == [False, False]
    assert seconds(run) == 200.0
    run.tick(1200)
    settle(thread)
    assert len(counts.on_pass) == 2
    assert seconds(run) == 200.0


@pytest.mark.feature("lab-passed-units-counted-beside-the-pass")
def test_a_unit_that_did_not_pass_is_counted_in_the_pass(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, thread = leased(lab, ["failed"])
    counts = Counts(run, monkeypatch)
    run.tick(1100)
    assert counts.on_pass == [True]
    assert thread.waiting == []
    assert seconds(run) == 100.0


@pytest.mark.feature("lab-passed-units-counted-beside-the-pass")
def test_the_pass_counts_the_next_unit_itself_while_too_many_wait(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(beside, "WAITING", 1)
    run, thread = leased(lab, ["passed", "passed"])
    counts = Counts(run, monkeypatch)
    run.tick(1100)
    assert seconds(run) == 100.0
    counts.released.set()
    settle(thread)
    assert sorted(counts.on_pass) == [False, True]
    assert seconds(run) == 200.0


@pytest.mark.feature("lab-passed-units-counted-beside-the-pass")
def test_a_count_that_fails_beside_the_pass_is_named_and_the_grade_ends(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    run, thread = leased(lab, ["passed"])

    def silent(job: queue.Job) -> bool:
        raise StoreSilent("no answer")

    monkeypatch.setattr(run.engine.queue, "tally", silent)
    with caplog.at_level(logging.WARNING, logger=beside.LOGGER_NAME):
        run.tick(1100)
        settle(thread)
    assert run.grade(HEAD_A).conclusion == "success"
    assert [line.getMessage() for line in caplog.records if line.name == beside.LOGGER_NAME] == [
        f"lab unit {scheduler.job_id(HEAD_A, unit(0))} is not counted: StoreSilent: no answer"
    ]


@pytest.mark.feature("lab-passed-units-counted-beside-the-pass")
def test_the_service_counts_passed_units_beside_its_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environ = shadow_environ(tmp_path, monkeypatch, "http://127.0.0.1:9")
    built = scheduler.build(environ, fake_redis(), LocalObjects(tmp_path / "objects"), Consumer([]))
    assert isinstance(built.counting, Beside)


@pytest.mark.feature("lab-passed-units-counted-beside-the-pass")
def test_a_high_mark_another_thread_raised_meanwhile_is_not_lowered(monkeypatch: pytest.MonkeyPatch) -> None:
    registry, labels = metrics.Registry(), {"kind": "static", "job": "lint"}

    class Raced:
        """The registry's lock, whose first holder is followed at once by another thread's higher mark."""

        def __init__(self) -> None:
            self.lock, self.met = threading.Lock(), False

        def __enter__(self) -> bool:
            return self.lock.__enter__()

        def __exit__(self, *ended: object) -> None:
            self.lock.release()
            if not self.met:
                self.met = True
                registry.rise(contract.JOB_MEMORY_HIGH_BYTES, 9.0, labels)

    monkeypatch.setattr(registry, "lock", Raced())
    registry.rise(contract.JOB_MEMORY_HIGH_BYTES, 5.0, labels)
    assert [*registry.values[contract.JOB_MEMORY_HIGH_BYTES].values()] == [9.0]
