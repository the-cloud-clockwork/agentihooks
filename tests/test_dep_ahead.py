"""A wide change is read on the processors the job may use, with the same tests named as by one processor."""

from collections.abc import Callable, Iterable, Iterator
from concurrent.futures.process import BrokenProcessPool
from typing import Any

import pytest

from scripts import ci_cpu_quota, dep_ahead, dep_names
from tests.test_dep_names import LIMITS, TESTS, TREE, _manifest

CHANGE = ("scripts/limits.py", LIMITS, LIMITS.replace("LIMIT = 3", "LIMIT = 30"))


class Beside:
    """Stands in for the processes: it works in this one, and notes what it was given or breaks."""

    started: list[int] = []
    given: list[str] = []
    broken = False

    def __init__(self, count: int, **_: Any) -> None:
        self.started.append(count)

    def map(self, work: Callable[[list[str]], list[Any]], shares: Iterable[list[str]]) -> Iterator[list[Any]]:
        if self.broken:
            raise BrokenProcessPool("a process ended")
        for share in shares:
            self.given.extend(share)
            yield work(share)

    def shutdown(self, **_: Any) -> None:
        self.started.append(0)


@pytest.fixture
def beside(monkeypatch: pytest.MonkeyPatch) -> type[Beside]:
    for name, value in (("started", []), ("given", []), ("broken", False)):
        monkeypatch.setattr(Beside, name, value)
    monkeypatch.setattr(dep_ahead, "ProcessPoolExecutor", Beside)
    monkeypatch.setattr(dep_ahead, "processes", lambda: 3)
    return Beside


def _upper(texts: list[str]) -> list[str | None]:
    return [text.upper() if text != "bad" else None for text in texts]


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_each_text_gets_its_own_answer_whatever_process_worked_on_it(beside: type[Beside]) -> None:
    texts = [f"{'x' * (index % 7)}{index}" for index in range(dep_ahead.MANY)] + ["bad"]
    pool = dep_ahead.Pool(_upper)
    assert pool.read(texts) == [*(text.upper() for text in texts[:-1]), None]
    assert sorted(beside.given) == sorted(texts)
    assert pool.read(["a"] * dep_ahead.SOME) == ["A"] * dep_ahead.SOME
    pool.close()
    assert beside.started == [3, 0]


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_a_small_step_and_a_job_of_one_processor_start_no_process(
    beside: type[Beside], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert dep_ahead.Pool(_upper).read(["a"] * (dep_ahead.MANY - 1)) == [None] * (dep_ahead.MANY - 1)
    monkeypatch.setattr(dep_ahead, "processes", lambda: 1)
    assert dep_ahead.Pool(_upper).read(["a"] * dep_ahead.MANY) == [None] * dep_ahead.MANY
    assert beside.started == []


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_processes_that_end_leave_every_text_to_the_caller_and_are_not_started_again(beside: type[Beside]) -> None:
    beside.broken = True
    pool = dep_ahead.Pool(_upper)
    assert pool.read(["a"] * dep_ahead.MANY) == [None] * dep_ahead.MANY
    assert pool.read(["a"] * 2 * dep_ahead.MANY) == [None] * 2 * dep_ahead.MANY
    assert beside.started == [3, 0]


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_no_more_processes_than_the_limit_of_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    for quota, wanted in ((2.0, 2), (0.5, 1), (16.0, dep_ahead.PROCESSES)):
        monkeypatch.setattr(ci_cpu_quota, "quota_cpus", lambda quota=quota: quota)
        monkeypatch.setattr(dep_ahead.os, "sched_getaffinity", lambda _: set(range(32)))
        assert dep_ahead.processes() == wanted


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
@pytest.mark.parametrize("broken", ["none", "nobody reads it", "it is read"])
def test_files_read_ahead_name_the_same_tests(
    beside: type[Beside], monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    tree = {**TREE, "scripts/limits.py": CHANGE[2]}
    if broken == "nobody reads it":
        tree["scripts/spare.py"] = "SPARE = (\n"
    if broken == "it is read":
        tree["scripts/derived.py"] = "from scripts.limits import LIMIT\nLIMIT = (\n"
    alone = dep_names.readers(_manifest(), [CHANGE], tree)
    assert beside.given == []
    monkeypatch.setattr(dep_ahead, "MANY", 1)
    assert dep_names.readers(_manifest(), [CHANGE], tree) == alone
    assert (alone == set(TESTS.values())) == (broken == "it is read")
    assert broken == "it is read" or TREE["scripts/user.py"] in beside.given
    assert beside.started == [3, 0]


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_a_real_process_reads_a_file_as_this_one_does(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dep_ahead, "processes", lambda: 2)
    texts = [*TREE.values(), *(f"VALUE = {index}\n" for index in range(dep_ahead.MANY)), "BROKEN = (\n"]
    pool = dep_ahead.Pool(dep_names.read_each)
    try:
        assert pool.read(texts) == [*map(dep_names.read, texts[:-1]), None]
    finally:
        pool.close()
