import re
import threading
from itertools import count
from threading import Event, Lock

import pytest

from scripts.ci_lab import queue, stored_kinds, turn_times
from scripts.inbox import store_calls
from scripts.storage.errors import StoreSilent
from tests.ci_lab.test_leases import unit
from tests.store_double import StoreDouble


class Seconds:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def seconds(monkeypatch: pytest.MonkeyPatch) -> Seconds:
    clock = Seconds()
    monkeypatch.setattr(turn_times, "clock", clock)
    monkeypatch.setattr(stored_kinds, "STORED", stored_kinds.Stored())
    return clock


def printed(capsys: pytest.CaptureFixture[str]) -> str:
    for thread in threading.enumerate():
        if thread.name == turn_times.LINE:
            thread.join(10)
    return capsys.readouterr().err


@pytest.mark.feature("lab-queue-turn-line")
def test_the_line_names_the_writes_that_held_the_turn_the_longest_first(
    capsys: pytest.CaptureFixture[str], seconds: Seconds
) -> None:
    holds = turn_times.Holds(read=lambda: None)
    for name, held in (("extend", 2.0), ("enqueue", 31.0), ("extend", 3.0)):
        with holds.taken(Lock(), name):
            seconds.now += held
        seconds.now += 5.0
    assert printed(capsys) == ""
    seconds.now = 59.0
    with holds.taken(Lock(), "claim"):
        seconds.now += 1.0
    assert printed(capsys) == (
        "turn of the queue held 37.0 of 60.0 s: enqueue 31.0 s in 1, extend 5.0 s in 2, claim 1.0 s in 1; "
        "a hand over between threads took 0 ms, a store read 0 ms\n"
    )
    with holds.taken(Lock(), "claim"):
        seconds.now += 1.0
    assert printed(capsys) == ""


@pytest.mark.feature("lab-queue-turn-line")
def test_a_store_read_that_fails_ends_no_write_and_is_named(
    capsys: pytest.CaptureFixture[str], seconds: Seconds
) -> None:
    def silent() -> None:
        raise StoreSilent("nats did not answer")

    holds = turn_times.Holds(read=silent)
    with holds.taken(Lock(), "claim"):
        seconds.now += turn_times.EVERY_S
    assert printed(capsys).endswith("a store read StoreSilent\n")


@pytest.mark.feature("lab-queue-turn-line")
def test_the_line_names_what_the_writes_waited_for_while_they_held_the_turn(
    capsys: pytest.CaptureFixture[str], seconds: Seconds
) -> None:
    holds = turn_times.Holds(read=lambda: None)
    around = store_calls.Count()
    with store_calls.into(around), holds.taken(Lock(), "claim"):
        asked = store_calls.CURRENT.get()
        assert asked is not None and asked is not around
        asked.add(3.0)
        asked.add(9.0)
        asked.named("first answer", 2.0)
        asked.named("commit", 6.0)
        asked.named("last sequence", 1.0)
        seconds.now += turn_times.EVERY_S
    assert (
        "claim 60.0 s in 1; it waited 12.0 s for all 2 requests, 6.0 s for 1 of commit, 2.0 s for 1 of first answer, "
        "1.0 s for 1 of last sequence; a hand over between threads"
    ) in printed(capsys)
    assert (around.calls, around.seconds) == (2, 12.0)
    assert store_calls.CURRENT.get() is None


@pytest.mark.feature("lab-queue-turn-line")
def test_a_store_read_that_hangs_holds_up_no_write(capsys: pytest.CaptureFixture[str], seconds: Seconds) -> None:
    answered = Event()
    holds = turn_times.Holds(read=lambda: answered.wait(10))
    with holds.taken(Lock(), "claim"):
        seconds.now += turn_times.EVERY_S
    assert not answered.is_set()
    assert capsys.readouterr().err == ""
    answered.set()
    assert "claim 60.0 s in 1;" in printed(capsys)


@pytest.mark.feature("lab-queue-turn-line")
def test_a_write_that_raises_is_counted_and_gives_the_turn_back(
    capsys: pytest.CaptureFixture[str], seconds: Seconds
) -> None:
    holds = turn_times.Holds(read=lambda: None)
    turn = Lock()
    with pytest.raises(StoreSilent), holds.taken(turn, "finish"):
        seconds.now += turn_times.EVERY_S
        raise StoreSilent("nats did not answer")
    assert "finish 60.0 s in 1;" in printed(capsys)
    assert not turn.locked()


@pytest.mark.feature("lab-queue-turn-line")
def test_every_write_of_the_queue_names_itself(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks = count()
    monkeypatch.setattr(turn_times, "clock", lambda: float(next(ticks)))
    jobs = queue.Queue(StoreDouble())
    jobs.enqueue([unit("a"), unit("b"), unit("c")], "h1", {})
    jobs.demote("h1")
    jobs.retain(["h1:test:a"])
    jobs.retire(["h1:test:b"])
    jobs.drop("h1")
    for _ in range(int(turn_times.EVERY_S)):
        jobs.extend("gone", "token", 1)
    assert set(re.findall(r"(\w+) [\d.]+ s in \d+", printed(capsys))) == {
        "enqueue",
        "demote",
        "retain",
        "retire",
        "drop",
        "extend",
    }
