"""A dead master resumed by the tick and a numbered master seat filled by it, each beside a start by hand: both take
the master launch lock and read the seat again inside it, so one seat never gets a second session."""

from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import context_recycle
from scripts.feature_checks import master_resume_lock
from scripts.swarm import fresh_proof, master_launch, master_lock
from scripts.swarm.store import MASTER, AgentRecord, SwarmError
from scripts.swarm_v2 import master_fill
from scripts.tick.steps import agents as agent_steps
from tests.swarm.test_cli import env  # noqa: F401
from tests.swarm.test_master_launch import ResumingRuntime, counted, stored_master_login, up  # noqa: F401

pytestmark = pytest.mark.unit

NOW = 1_791_380_000_000
HELD = "the master launch lock of swarm sw is held by {}, so no second master starts"
Pass = Callable[[], list[str]]


class Swarm:
    """Swarm sw with one front door master, the passes of its tick and a start by hand beside them."""

    def __init__(self, store: Any, ledger: Any, runtime: ResumingRuntime) -> None:
        self.store, self.ledger, self.runtime = store, ledger, runtime
        self.front = store.next_name("sw", MASTER, 10)
        record = AgentRecord(
            self.front,
            MASTER,
            MASTER,
            pane_id="w1:m1",
            harness="claude",
            conversation_id="conv-1",
            profile="master",
            seat="master@sw",
            started_at=10,
        )
        store.put_agent("sw", record)
        store.seats.occupy("master@sw", self.front, 10)

    def resume(self) -> list[str]:
        """What one reap pass did about the front door master."""
        return agent_steps._reap("sw", self.store, self.ledger, self.runtime, {}, NOW)

    def fill(self) -> list[str]:
        """What one pass did about the second master seat, beside a live front door."""
        self.runtime.live.add(self.front)
        counted(self.store, 2)
        return master_fill.run("sw", self.store.config("sw"), self.store, self.runtime, {"phases": []}, NOW)

    def by_hand(self, choice: str) -> None:
        """Run master up with ``choice``."""
        master_launch.up(self.store, "sw", self.runtime, NOW, choice, input, print)

    def sessions(self) -> list[str]:
        """The seat task of every master session opened, resumed ones first."""
        return [MASTER for _ in self.runtime.resumed] + [task["id"] for _, task in self.runtime.masters]


@pytest.fixture
def swarm(up: tuple[Any, Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch) -> Swarm:  # noqa: F811
    monkeypatch.setattr(context_recycle, "_used", lambda _session: 240_000)
    return Swarm(*up)


def once(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, act: Callable[[], Any]) -> list[Any]:
    """Run ``act`` right before the first call of ``owner.name``; the answer it gave, or the refusal it raised."""
    real, answers = getattr(owner, name), list[Any]()

    def racing(*given: Any, **named: Any) -> Any:
        if not answers:
            answers.append(None)
            try:
                answers[0] = act()
            except SwarmError as refused:
                answers[0] = str(refused)
        return real(*given, **named)

    monkeypatch.setattr(owner, name, racing)
    return answers


@pytest.mark.feature("master-resume-takes-lock")
def test_the_tick_does_not_resume_a_master_that_is_being_brought_back_by_hand(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = once(monkeypatch, swarm.runtime, "resume", swarm.resume)
    swarm.by_hand(master_launch.LAST)
    assert swarm.sessions() == [MASTER]
    assert said == [[HELD.format("master up")]]


@pytest.mark.feature("master-resume-takes-lock")
@pytest.mark.parametrize("choice", [master_launch.LAST, master_launch.NEW])
def test_a_start_by_hand_is_refused_while_the_tick_resumes_the_dead_master(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    refused = once(monkeypatch, swarm.runtime, "resume", lambda: swarm.by_hand(choice))
    assert swarm.resume() == [f"resumed {swarm.front}"]
    assert swarm.sessions() == [MASTER]
    assert refused == [HELD.format("dead master resume")]


@pytest.mark.feature("master-resume-takes-lock")
@pytest.mark.parametrize("choice", [master_launch.LAST, master_launch.NEW])
def test_a_master_that_came_back_before_the_tick_took_the_lock_is_not_resumed_again(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    once(monkeypatch, master_lock, "held", lambda: swarm.by_hand(choice))
    assert swarm.resume() == []
    assert swarm.sessions() == [MASTER]


@pytest.mark.feature("master-resume-takes-lock")
def test_a_seat_a_start_by_hand_took_after_the_pass_read_it_is_not_filled_again(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch
) -> None:
    once(monkeypatch, swarm.runtime, "has_capacity", lambda: swarm.by_hand(master_launch.NEW))
    assert swarm.fill() == ["master launch skipped in seat master-2@sw: another start holds the seat"]
    assert swarm.sessions() == ["master-2"]


@pytest.mark.feature("master-resume-takes-lock")
def test_the_fill_is_refused_while_a_start_by_hand_takes_the_seat(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm.runtime.live.add(swarm.front)
    counted(swarm.store, 2)
    said = once(monkeypatch, swarm.store, "next_name", swarm.fill)
    swarm.by_hand(master_launch.NEW)
    assert swarm.sessions() == ["master-2"]
    assert said == [[HELD.format("master up")]]
    assert swarm.fill() == []


@pytest.mark.feature("master-resume-takes-lock")
@pytest.mark.parametrize(("path", "opened"), [("resume", MASTER), ("fill", "master-2")])
def test_both_paths_are_refused_while_another_start_runs_and_pass_right_after(
    swarm: Swarm, path: str, opened: str
) -> None:
    run: Pass = getattr(swarm, path)
    with master_lock.held(swarm.store, "sw", "master up"):
        assert run() == [HELD.format("master up")]
        assert swarm.sessions() == []
    assert len(run()) == 1
    assert swarm.sessions() == [opened]
    assert swarm.store.redis.get(master_lock.key(swarm.store, "sw")) is None


@pytest.mark.feature("master-resume-takes-lock")
def test_a_numbered_seat_gives_the_lock_back_once_its_record_is_written(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch
) -> None:
    def seen() -> tuple[Any, list[str]]:
        seats = [agent.seat for agent in swarm.store.agents("sw")]
        return swarm.store.redis.get(master_lock.key(swarm.store, "sw")), seats

    during = once(monkeypatch, swarm.runtime, "spawn", seen)
    assert len(swarm.fill()) == 1
    assert during == [(None, ["master@sw", "master-2@sw"])]


@contextmanager
def unlocked(*_given: Any) -> Generator[str]:
    yield ""


@pytest.mark.feature("master-resume-takes-lock")
@pytest.mark.parametrize(
    "fault", ["", "resume unlocked", "fill unlocked", "lock kept through the launch", "seat not read again"]
)
def test_the_registered_check_fails_once_a_path_leaves_the_lock_or_the_second_look(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    if fault == "resume unlocked":
        monkeypatch.setattr(agent_steps, "_lost_master", lambda *_given: agent_steps.tick._lost())
    elif fault == "fill unlocked":
        monkeypatch.setattr(master_fill, "master_lock", SimpleNamespace(held=unlocked))
    elif fault == "lock kept through the launch":
        monkeypatch.setattr(ExitStack, "close", lambda _stack: None)
    elif fault:
        monkeypatch.setattr(master_fill, "_recorded_seats", lambda *_given: set[str]())
    assert master_resume_lock.locked() is not bool(fault)
    assert fresh_proof.CHECKS["master-resume-takes-lock"] is master_resume_lock.locked
