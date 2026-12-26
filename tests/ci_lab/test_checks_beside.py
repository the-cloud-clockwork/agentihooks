import logging
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import wait
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from scripts.ci_lab import inbox as intake
from scripts.ci_lab.inbox import BusInbox
from scripts.ci_lab.webhooks import GATE_JOB, HeadEvent, envelope
from scripts.storage.errors import StoreSilent
from tests.ci_lab.test_scheduler import ACTOR, BASE, HEAD_A, HEAD_B, REPO, Delivery, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_scheduler_intake import Pages, head
from tests.ci_lab.test_scheduler_shadow import completed_check, read_name

lab = _lab
WAIT_S = 20.0


@dataclass
class Recorder:
    """A shadow recorder that waits until released on any thread but the pass's own."""

    released: threading.Event = field(default_factory=threading.Event)
    seen: list[tuple[str, bool]] = field(default_factory=list[tuple[str, bool]])

    def __call__(self, check: Mapping[str, Any]) -> None:
        on_pass = threading.current_thread() is threading.main_thread()
        if not on_pass:
            self.released.wait(WAIT_S)
        self.seen.append((read_name(check), on_pass))


def settle(inbox: BusInbox) -> None:
    assert not wait(inbox.recording, WAIT_S).not_done


def checks(count: int) -> list[Delivery]:
    return [Delivery(replace(completed_check(f"job {number}", "success"), id=str(number))) for number in range(count)]


@pytest.mark.feature("lab-completed-checks-beside-the-pass")
def test_a_new_commit_behind_slow_check_records_is_taken_in_and_graded_once(lab: Callable[..., Run]) -> None:
    run, recorder = lab({HEAD_A: plan({"lint": (unit(1),)})}), Recorder()
    event = HeadEvent("push", REPO, HEAD_A, BASE, ACTOR, "pushed")
    before, pushed = checks(3), Delivery(envelope(event))
    inbox = BusInbox(Pages([*before, pushed]), observe=recorder, beside=True)
    run.engine.ports = replace(run.engine.ports, inbox=inbox)
    assert any(action.startswith("grading ") for action in run.tick(1000))
    assert pushed.acked
    assert recorder.seen == []
    assert not any(check.acked for check in before)
    recorder.released.set()
    settle(inbox)
    assert recorder.seen == [("job 0", False), ("job 1", False), ("job 2", False)]
    assert all(check.acked for check in before)
    assert not any(action.startswith("grading ") for action in run.tick(1100))
    assert [grade.head for grade in run.grades()] == [HEAD_A]


@pytest.mark.feature("lab-completed-checks-beside-the-pass")
def test_a_passed_gate_check_still_names_its_commit_in_the_pass_that_reads_it() -> None:
    recorder = Recorder()
    gate, failed = Delivery(completed_check(GATE_JOB, "success")), Delivery(completed_check(GATE_JOB, "failure"))
    inbox = BusInbox(Pages([gate, failed]), observe=recorder, beside=True)
    [named] = inbox.heads()
    assert named.event.head == HEAD_A
    assert recorder.seen == [(GATE_JOB, True)]
    assert not gate.acked
    inbox.confirm()
    assert gate.acked
    recorder.released.set()
    settle(inbox)
    assert recorder.seen == [(GATE_JOB, True), (GATE_JOB, False)]
    assert failed.acked


@pytest.mark.feature("lab-completed-checks-beside-the-pass")
def test_intake_stops_fetching_while_too_many_checks_wait_and_the_next_pass_reads_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(intake, "BESIDE", 4)
    recorder, last = Recorder(), head(1)
    pages = Pages([*checks(4), last])
    inbox = BusInbox(pages, batch=2, observe=recorder, beside=True)
    assert inbox.heads() == []
    assert len(pages.asked) == 2
    assert inbox.heads() == []
    assert len(pages.asked) == 2
    recorder.released.set()
    settle(inbox)
    assert [item.event.head for item in inbox.heads()] == [last.event.data["head"]]


@pytest.mark.feature("lab-completed-checks-beside-the-pass")
def test_a_check_whose_record_fails_stays_unacknowledged_and_the_next_one_is_recorded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: list[str] = []

    def record(check: Mapping[str, Any]) -> None:
        if not seen:
            seen.append("failed")
            raise StoreSilent("no answer")
        seen.append(read_name(check))

    first, second = checks(2)
    inbox = BusInbox(Pages([first, second]), observe=record, beside=True)
    with caplog.at_level(logging.WARNING, logger=intake.LOGGER_NAME):
        assert inbox.heads() == []
        settle(inbox)
    assert (first.acked, first.termed, second.acked) == (False, False, True)
    assert seen == ["failed", "job 1"]
    assert [line.getMessage() for line in caplog.records] == ["lab check 0 is not recorded: StoreSilent: no answer"]


@pytest.mark.feature("lab-completed-checks-beside-the-pass")
@pytest.mark.parametrize("data", [{"action": "completed"}, {"check_run": None}])
def test_an_unreadable_check_is_ended_beside_the_pass(data: dict[str, Any]) -> None:
    broken = Delivery(replace(completed_check("lint", "success"), data=data))
    inbox = BusInbox(Pages([broken, head(2)]), beside=True)
    assert len(inbox.heads()) == 1
    settle(inbox)
    assert (broken.acked, broken.termed) == (False, True)


@pytest.mark.feature("lab-completed-checks-beside-the-pass")
def test_an_inbox_not_set_beside_records_in_the_pass() -> None:
    recorder = Recorder()
    [check] = checks(1)
    inbox = BusInbox(Pages([check, Delivery(envelope(HeadEvent("push", REPO, HEAD_B, BASE, ACTOR, "pushed")))]))
    inbox.observe = recorder
    assert len(inbox.heads()) == 1
    assert recorder.seen == [("job 0", True)]
    assert check.acked


@pytest.mark.feature("lab-completed-checks-beside-the-pass")
def test_the_observer_takes_one_check_at_a_time_while_the_pass_reads_a_gate_check() -> None:
    entered, overlapped, busy = threading.Event(), threading.Event(), threading.Lock()

    def record(check: Mapping[str, Any]) -> None:
        if not busy.acquire(blocking=False):
            overlapped.set()
            return
        entered.set()
        overlapped.wait(0.2)
        busy.release()

    inbox = BusInbox(Pages([*checks(1)]), observe=record, beside=True)
    assert inbox.heads() == []
    assert entered.wait(WAIT_S)
    inbox.consumer = Pages([Delivery(completed_check(GATE_JOB, "success"))])
    assert len(inbox.heads()) == 1
    settle(inbox)
    assert not overlapped.is_set()
