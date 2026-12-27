import hashlib
import json
from typing import Any

import pytest

from scripts.events.redis_state import AtomicStateStore
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import first_delivery
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit
DAY = 86400
NOW = 30 * DAY
STARTED: list[str] = []


def start_once(event: dict[str, Any], delivery_id: str, state: Any) -> None:
    if first_delivery(state, event["owner"], delivery_id):
        STARTED.append(delivery_id)


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch) -> AtomicStateStore:
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "cloud")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    STARTED.clear()
    return AtomicStateStore(StoreDouble(), "scheduler-member")


def mark(state: AtomicStateStore, delivery_id: str) -> str:
    key = "delivered." + hashlib.sha256(json.dumps(["owner", delivery_id]).encode()).hexdigest()
    state.create(key, delivery_id.encode())
    return key


def old_mark(state: AtomicStateStore, number: int) -> str:
    return mark(state, f"{number:032x}:{number:032x}")


def pod(state: AtomicStateStore, machine: str, *, now: float = 0) -> Scheduler:
    """The scheduler of a pod whose one interval was last started at now."""
    scheduler = Scheduler(state, machine=machine)
    scheduler.interval(owner="owner", payload="sweep", every=60, now=now, slot=start_once)
    return scheduler


def kept(state: AtomicStateStore, *schedulers: Scheduler) -> list[bool]:
    return [state.get(scheduler.name("entries")) is not None for scheduler in schedulers]


@pytest.mark.feature("scheduler-dead-history-reap")
def test_a_mark_no_pending_row_names_is_removed(state: AtomicStateStore) -> None:
    keys = [old_mark(state, number) for number in range(3)]
    Scheduler(state, machine="own").run_due(now=NOW)
    assert state.get_many(keys) == [None, None, None]


@pytest.mark.feature("scheduler-dead-history-reap")
def test_a_mark_of_a_delivery_still_pending_on_another_pod_stays_and_stops_a_second_run(
    state: AtomicStateStore,
) -> None:
    sibling = pod(state, "sibling", now=NOW - 60)
    sibling.change(lambda document: Scheduler._claim(document, NOW))
    [row] = sibling.records()
    key = mark(state, f"{row['pending']['id']}:{row['pending']['slots'][0]['id']}")
    spent = old_mark(state, 1)
    Scheduler(state, machine="own").run_due(now=NOW)
    assert state.get(key) is not None and state.get(spent) is None
    sibling.run_due(now=NOW + 1)
    assert STARTED == []


@pytest.mark.feature("scheduler-dead-history-reap")
def test_a_delivery_claimed_and_marked_after_the_marks_were_listed_keeps_its_mark(
    state: AtomicStateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    sibling = pod(state, "sibling", now=NOW - 60)
    spent = old_mark(state, 1)
    listed = state.redis.hscan_iter
    written: list[str] = []

    def listing(name: str, match: str | None = None, count: int | None = None) -> Any:
        found = list(listed(name, match=match, count=count))
        if not written:
            sibling.change(lambda document: Scheduler._claim(document, NOW))
            [row] = sibling.records()
            written.append(mark(state, f"{row['pending']['id']}:{row['pending']['slots'][0]['id']}"))
        return iter(found)

    monkeypatch.setattr(state.redis, "hscan_iter", listing)
    Scheduler(state, machine="own").run_due(now=NOW)
    assert len(written) == 1
    assert state.get(written[0]) is not None and state.get(spent) is None


@pytest.mark.feature("scheduler-dead-history-reap")
def test_a_mark_no_schedule_made_stays(state: AtomicStateStore) -> None:
    key = mark(state, "by hand")
    Scheduler(state, machine="own").run_due(now=NOW)
    assert state.get(key) is not None


@pytest.mark.feature("scheduler-dead-history-reap")
def test_the_document_of_a_pod_nothing_served_for_seven_days_is_removed(state: AtomicStateStore) -> None:
    gone, recent = pod(state, "gone", now=NOW - 7 * DAY - 60), pod(state, "recent", now=NOW - 7 * DAY - 59)
    own = pod(state, "own", now=0)
    own.run_due(now=NOW)
    assert kept(state, gone, recent, own) == [False, True, True]


@pytest.mark.feature("scheduler-dead-history-reap")
def test_a_document_with_only_finished_or_no_rows_is_removed(state: AtomicStateStore) -> None:
    finished, empty = pod(state, "finished"), Scheduler(state, machine="empty")
    finished.update(finished.records()[0]["id"], lambda row: row.update(state="cancelled"))
    empty.state.create(empty.name("entries"), b'{"entries": {}, "retired": {}}')
    Scheduler(state, machine="own").run_due(now=NOW)
    assert kept(state, finished, empty) == [False, False]
    later = empty.timer(owner="owner", payload="back", delay=60, now=NOW)
    assert [row["id"] for row in empty.records()] == [later.id]


@pytest.mark.feature("scheduler-dead-history-reap")
@pytest.mark.parametrize(
    "sign",
    [
        {"lease": {"token": "t", "expires": NOW + 60}},
        {"last_lease": {"machine": "sibling", "seat": "", "at": NOW - DAY}},
    ],
)
def test_a_document_its_scheduler_served_lately_stays(state: AtomicStateStore, sign: dict[str, Any]) -> None:
    sibling = pod(state, "sibling")
    sibling.change(lambda document: document.update(sign))
    Scheduler(state, machine="own").run_due(now=NOW)
    assert kept(state, sibling) == [True]


@pytest.mark.feature("scheduler-dead-history-reap")
def test_a_document_with_a_future_an_unstarted_or_an_undated_row_stays(state: AtomicStateStore) -> None:
    future, unstarted, undated = pod(state, "future"), Scheduler(state, machine="unstarted"), pod(state, "undated")
    future.timer(owner="operator", payload="next year", delay=400 * DAY, now=0, slot=start_once)
    unstarted.timer(owner="operator", payload="never started", delay=1, now=0)
    undated.update(undated.records()[0]["id"], lambda row: row.update(due=None))
    Scheduler(state, machine="own").run_due(now=NOW)
    assert kept(state, future, unstarted, undated) == [True, True, True]


@pytest.mark.feature("scheduler-dead-history-reap")
def test_a_swarms_document_and_every_document_outside_a_hive_stay(
    state: AtomicStateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm = Scheduler(state, namespace="agentihooks:swarm:proof:seat-crons")
    swarm.interval(owner="owner", payload="sweep", every=60, now=0, slot=start_once)
    sibling = pod(state, "sibling")
    Scheduler(state, machine="own").run_due(now=NOW)
    assert kept(state, swarm, sibling) == [True, False]
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID")
    workstation, spent = pod(state, "workstation"), old_mark(state, 1)
    Scheduler(state, machine="own").run_due(now=NOW)
    assert kept(state, workstation) == [True] and state.get(spent) is None


@pytest.mark.feature("scheduler-dead-history-reap")
def test_a_document_written_since_it_was_read_stays(state: AtomicStateStore, monkeypatch: pytest.MonkeyPatch) -> None:
    sibling = pod(state, "sibling")
    delete = state.delete

    def back_first(key: str, revision: int) -> int:
        sibling.interval(owner="owner", payload="back", every=60, now=NOW, slot=start_once)
        return delete(key, revision)

    monkeypatch.setattr(state, "delete", back_first)
    Scheduler(state, machine="own").run_due(now=NOW)
    assert kept(state, sibling) == [True]


@pytest.mark.feature("scheduler-dead-history-reap")
def test_a_pass_removes_a_hundred_and_a_drained_store_is_listed_hourly(state: AtomicStateStore) -> None:
    keys = [old_mark(state, number) for number in range(101)]
    own = Scheduler(state, machine="own")

    def left() -> int:
        return sum(entry is not None for entry in state.get_many(keys))

    own.run_due(now=NOW)
    assert left() == 1
    own.run_due(now=NOW + 1)
    assert left() == 0
    late = old_mark(state, 200)
    own.run_due(now=NOW + 3600)
    assert state.get(late) is not None
    own.run_due(now=NOW + 3601)
    assert state.get(late) is None


@pytest.mark.feature("scheduler-dead-history-reap")
def test_the_scheduler_of_a_swarms_document_removes_nothing(state: AtomicStateStore) -> None:
    key = old_mark(state, 1)
    Scheduler(state, namespace="agentihooks:swarm:proof:seat-crons").run_due(now=NOW)
    assert state.get(key) is not None


@pytest.mark.feature("scheduler-dead-history-reap")
def test_a_pass_with_due_work_removes_history_too(state: AtomicStateStore) -> None:
    key, own = old_mark(state, 1), pod(state, "own", now=NOW - 60)
    assert own.run_due(now=NOW) == 1
    assert len(STARTED) == 1 and state.get(key) is None


@pytest.mark.feature("scheduler-dead-history-reap")
@pytest.mark.parametrize("broken", [b"{", b'{"entries": {"x": {}}}', b'{"entries": {"x": {"pending": {"slots": []}}}}'])
def test_a_document_that_does_not_read_ends_no_pass_and_keeps_the_history(
    state: AtomicStateStore, broken: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    key, own = old_mark(state, 1), pod(state, "own", now=NOW - 60)
    state.create(Scheduler(state, machine="broken").name("entries"), broken)
    assert own.run_due(now=NOW) == 1
    assert state.get(key) is not None
    assert "a stored document does not read" in caplog.text
