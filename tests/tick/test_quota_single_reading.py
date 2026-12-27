from threading import Event, Lock
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import capacity, quota_notice, tick
from scripts.tick import cpu_worker, quota_path
from scripts.tick.deadline import Deadline
from scripts.tick.ports.records import RevisionConflict


class Owner:
    def __init__(self) -> None:
        self.rows: list[str] = ["earlier pass"]
        self.accepted: list[list[str]] = []

    def quota_snapshot(self) -> None:
        raise AssertionError("the reading is replaced")

    def quota_accept(self, decision: dict[str, Any], details: dict[str, Any]) -> dict[str, Any]:
        self.accepted.append(self.rows)
        return decision


def seat(name: str, account: str = "pool") -> SimpleNamespace:
    return SimpleNamespace(name=name, harness="claude", account=account)


@pytest.fixture
def parent(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    lock = Lock()
    state: dict[str, Any] = {
        "config": "same",
        "panic": None,
        "numeric": {"demand": {"eng": 1}},
        "agents": [seat("one"), seat("two")],
    }
    during: list[Any] = []
    readings: list[dict[str, Any]] = []

    def gather(slug: str, config: Any, store: Any, ledger: Any, runtime: Any, now_ms: int) -> dict[str, Any]:
        assert not lock.locked()
        readings.append(state["numeric"])
        runtime.rows = ["this pass"]
        for act in during:
            act()
        return {"prepared": {}, "numeric": state["numeric"], "details": {}}

    applied = Mock(side_effect=lambda *args: ["stored"] if lock.locked() else ["stored without the lock"])
    monkeypatch.setattr(tick, "PLACING", lock)
    monkeypatch.setattr(tick.panic, "state", lambda store, slug: state["panic"])
    monkeypatch.setattr(quota_path, "gather", gather)
    monkeypatch.setattr(capacity, "apply", applied)
    monkeypatch.setattr(quota_notice, "notices", Mock(return_value=["notice"]))
    return SimpleNamespace(
        lock=lock,
        state=state,
        during=during,
        readings=readings,
        applied=applied,
        runtime=Owner(),
        store=SimpleNamespace(config=lambda slug: state["config"], agents=lambda slug: list(state["agents"])),
    )


def refresh(parent: SimpleNamespace, deadline: Deadline) -> list[str]:
    return quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, deadline)


@pytest.mark.feature("quota-single-bounded-reading")
def test_inputs_that_move_while_quota_computes_still_store_the_decision_of_the_one_reading(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    computed: list[Any] = []

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        assert not parent.lock.locked()
        assert parent.runtime.rows == ["earlier pass"]
        computed.append(numeric)
        parent.state["numeric"] = {"demand": {"eng": 2}}
        parent.state["agents"].pop()
        return SimpleNamespace(value={"attempt": len(computed)}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)

    assert refresh(parent, Deadline.after(10)) == ["stored", "notice"]
    assert computed == parent.readings == [{"demand": {"eng": 1}}]
    assert parent.applied.call_args.args[6] == {"decision": {"attempt": 1}}
    assert not parent.lock.locked()


@pytest.mark.feature("quota-single-bounded-reading")
@pytest.mark.parametrize("placed", [seat("three"), seat("two", "other")], ids=["new seat", "seat on another account"])
def test_a_seat_placed_while_quota_computes_is_read_and_computed_before_the_decision_is_stored(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, placed: SimpleNamespace
) -> None:
    computed: list[Any] = []

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        computed.append(numeric)
        if len(computed) == 1:
            parent.state["agents"].append(placed)
            parent.state["numeric"] = {"demand": {"eng": 0}}
        return SimpleNamespace(value={"attempt": len(computed)}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)

    assert refresh(parent, Deadline.after(10)) == ["stored", "notice"]
    assert computed == parent.readings == [{"demand": {"eng": 1}}, {"demand": {"eng": 0}}]
    parent.applied.assert_called_once()
    assert parent.applied.call_args.args[6] == {"decision": {"attempt": 2}}


@pytest.mark.feature("quota-single-bounded-reading")
def test_a_placing_step_takes_the_placement_lock_while_the_quota_inputs_are_read(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken: list[bool] = []

    def master_step() -> None:
        taken.append(parent.lock.acquire(blocking=False))
        parent.lock.release()

    parent.during.append(master_step)
    monkeypatch.setattr(cpu_worker.WORKER, "run", Mock(return_value=SimpleNamespace(value={}, pid=1, cpu_s=0.1)))

    assert refresh(parent, Deadline.after(10)) == ["stored", "notice"]
    assert taken == [True]


@pytest.mark.feature("quota-single-bounded-reading")
def test_a_seat_placed_during_the_quota_reading_is_read_before_the_decision_is_stored(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def place() -> None:
        if len(parent.readings) == 1:
            parent.state["agents"].append(seat("three"))
            parent.state["numeric"] = {"demand": {"eng": 0}}

    parent.during.append(place)
    monkeypatch.setattr(cpu_worker.WORKER, "run", Mock(return_value=SimpleNamespace(value={}, pid=1, cpu_s=0.1)))

    assert refresh(parent, Deadline.after(10)) == ["stored", "notice"]
    assert parent.readings == [{"demand": {"eng": 1}}, {"demand": {"eng": 0}}]
    parent.applied.assert_called_once()


@pytest.mark.feature("quota-single-bounded-reading")
def test_the_quota_reading_reaches_the_shared_runtime_before_its_decision_is_accepted(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cpu_worker.WORKER, "run", Mock(return_value=SimpleNamespace(value={}, pid=1, cpu_s=0.1)))
    refresh(parent, Deadline.after(10))
    assert parent.runtime.accepted == [["this pass"]]


@pytest.mark.feature("quota-single-bounded-reading")
def test_a_quota_reading_that_outlasts_the_deadline_lets_go_of_the_placement_lock_at_once(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, finish, ended = Event(), Event(), Event()

    def slow() -> None:
        started.set()
        assert finish.wait(10.0)
        ended.set()

    parent.during.append(slow)
    worker = Mock()
    monkeypatch.setattr(cpu_worker.WORKER, "run", worker)
    try:
        with pytest.raises(cpu_worker.Expired, match="^quota snapshot deadline ended$"):
            refresh(parent, Deadline.after(0.2))
        assert started.is_set()
        assert not ended.is_set()
        assert parent.lock.acquire(blocking=False)
    finally:
        finish.set()
    assert ended.wait(10.0)
    assert parent.runtime.rows == ["earlier pass"]
    worker.assert_not_called()
    parent.applied.assert_not_called()


@pytest.mark.feature("quota-single-bounded-reading")
def test_a_deadline_that_ends_while_the_quota_step_waits_for_the_lock_stores_nothing(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]

    class Late:
        def __enter__(self) -> None:
            clock[0] = 10.0

        def __exit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(tick, "PLACING", Late())
    monkeypatch.setattr(cpu_worker.WORKER, "run", Mock(return_value=SimpleNamespace(value={}, pid=1, cpu_s=0.1)))
    with pytest.raises(cpu_worker.Expired, match="^quota application deadline ended$"):
        refresh(parent, Deadline(10.0, lambda: clock[0]))
    assert len(parent.readings) == 1
    parent.applied.assert_not_called()


@pytest.mark.feature("quota-single-bounded-reading")
@pytest.mark.parametrize("changed", ["config", "panic"])
def test_settings_or_panic_that_change_during_the_quota_reading_store_nothing(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    parent.during.append(lambda: parent.state.update({changed: "changed"}))
    monkeypatch.setattr(cpu_worker.WORKER, "run", Mock(return_value=SimpleNamespace(value={}, pid=1, cpu_s=0.1)))
    with pytest.raises(RevisionConflict, match="^quota placement authority changed$"):
        refresh(parent, Deadline.after(10))
    parent.applied.assert_not_called()
    assert not parent.lock.locked()


@pytest.mark.feature("quota-single-bounded-reading")
def test_an_error_of_the_quota_reading_itself_is_raised_as_it_is(parent: SimpleNamespace) -> None:
    def fail() -> None:
        raise TimeoutError("store gave no answer")

    parent.during.append(fail)
    with pytest.raises(TimeoutError, match="^store gave no answer$"):
        refresh(parent, Deadline.after(10))
    assert not parent.lock.locked()
