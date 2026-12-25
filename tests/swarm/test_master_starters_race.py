"""Two master starters in one pass launch exactly one front door master, because each takes the swarm's master
launch lock before it reads the master seats and keeps it through the launch."""

import json
from collections.abc import Callable
from contextlib import suppress
from typing import Any

import pytest

from scripts.swarm import master_fallback, master_launch
from scripts.swarm.store import MASTER, AgentRecord, SwarmError
from scripts.tick.steps import masters
from tests.swarm.test_cli import env  # noqa: F401
from tests.swarm.test_master_launch import ResumingRuntime, gone_master, stored_master_login, up  # noqa: F401

pytestmark = pytest.mark.unit

NOW = 1_791_380_000_000
WATCHED = {master_fallback.SWARMS: "sw", master_fallback.MINUTES: "0"}


@pytest.fixture
def swarm(up: tuple[Any, Any, ResumingRuntime]) -> tuple[Any, ResumingRuntime]:  # noqa: F811
    """The created swarm sw with no master, and its runtime."""
    store, _, rt = up
    return store, rt


def master_up(store: Any, rt: ResumingRuntime, choice: str, refusals: list[str]) -> Callable[[str], int]:
    """The launch a fallback starter's detached process runs, master up with ``choice``, run in this process and
    answering its exit code; each refusal it prints is kept in ``refusals``."""

    def launch(slug: str) -> int:
        """Run master up for ``slug`` and answer 0 when it launched, 1 when it refused."""
        try:
            master_launch.up(store, slug, rt, NOW, choice, input, print)
        except SwarmError as refused:
            refusals.append(str(refused))
            return 1
        return 0

    return launch


@pytest.mark.feature("master-launch-lock")
@pytest.mark.parametrize("choice", [master_launch.NEW, master_launch.REPLACE])
def test_a_fallback_starter_racing_the_tick_master_step_launches_exactly_one_master(
    swarm: tuple[Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    store, rt = swarm
    capacity, passes, refusals = rt.has_capacity, [], []
    launch = master_up(store, rt, choice, refusals)

    def racing(config: Any) -> bool:
        """Run the master fallback pass once, after the tick read the master seats and before it launches."""
        if not passes:
            passes.append([])
            passes.append(master_fallback.check(store, WATCHED, rt.live_names, NOW, {}, launch))
        return capacity(config)

    monkeypatch.setattr(rt, "has_capacity", racing)
    said = masters._master("sw", store.config("sw"), store, rt, NOW)
    assert len(rt.masters) == 1
    assert said[0] == f"spawned master {rt.masters[0][0]}"
    assert passes[1] == [json.dumps({"swarm": "sw", "master_up": 1, "at": NOW})]
    assert refusals == ["the master launch lock of swarm sw is held by tick master, so no second master starts"]


@pytest.mark.feature("master-launch-lock")
def test_the_tick_master_step_waits_while_master_up_launches(
    swarm: tuple[Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, rt = swarm
    spawn, ticked = rt.spawn, []

    def racing(config: Any, lane: str, name: str, task: dict[str, Any]) -> Any:
        """Run the tick master step once while master up launches its master."""
        if not ticked:
            ticked.append(masters._master("sw", store.config("sw"), store, rt, NOW))
        return spawn(config, lane, name, task)

    monkeypatch.setattr(rt, "spawn", racing)
    master_launch.up(store, "sw", rt, NOW, master_launch.NEW, input, print)
    assert ticked == [["the master launch lock of swarm sw is held by master up, so no second master starts"]]
    assert len(rt.masters) == 1


@pytest.mark.feature("woken-slave-revive-lock")
def test_the_tick_master_step_waits_while_the_last_master_is_brought_back_by_hand(
    swarm: tuple[Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, rt = swarm
    name = gone_master(store)
    resume, ticked = rt.resume, []

    def racing(config: Any, agent: Any, text: str) -> Any:
        """Run the tick master step once while the last master opens."""
        ticked.append(masters._master("sw", store.config("sw"), store, rt, NOW))
        return resume(config, agent, text)

    monkeypatch.setattr(rt, "resume", racing)
    launched = master_launch.up(store, "sw", rt, NOW, master_launch.LAST, input, print)
    assert ticked == [["the master launch lock of swarm sw is held by master up, so no second master starts"]]
    assert launched.master == name and rt.masters == []
    assert [agent.name for agent in store.agents("sw")] == [name]


@pytest.mark.feature("woken-slave-revive-lock")
@pytest.mark.parametrize("state", ["starting", "working"])
def test_a_master_started_during_the_question_keeps_the_last_one_from_coming_back(
    swarm: tuple[Any, ResumingRuntime], state: str
) -> None:
    store, rt = swarm
    gone_master(store)
    said: list[str] = []

    def answer(question: str) -> str:
        """Let the tick start a master while the question is open, then pick the last one and refuse a new one."""
        if "Choose" not in question:
            return "n"
        started = AgentRecord("master@a1b2c3-0009", MASTER, MASTER, seat="master@sw", state=state, started_at=NOW)
        store.put_agent("sw", started)
        if state == "working":
            rt.live.add(started.name)
        return "1"

    with pytest.raises(SwarmError, match="no master started"):
        master_launch.up(store, "sw", rt, NOW, "", answer, said.append)
    assert rt.resumed == [] and rt.masters == []
    assert said[-1].startswith("The last master cannot be resumed: ")


@pytest.mark.feature("woken-slave-revive-lock")
@pytest.mark.parametrize(("started_at", "resumed"), [(NOW, 0), (5, 1)])
def test_a_last_master_still_starting_is_resumed_only_past_its_start_deadline(
    swarm: tuple[Any, ResumingRuntime], started_at: int, resumed: int
) -> None:
    store, rt = swarm
    last = AgentRecord(
        "master@a1b2c3-0009",
        MASTER,
        MASTER,
        harness="claude",
        conversation_id="conv-9",
        seat="master@sw",
        state="starting",
        started_at=started_at,
    )
    store.put_agent("sw", last)
    with suppress(SwarmError):
        master_launch.up(store, "sw", rt, NOW, master_launch.LAST, input, print)
    assert [name for name, *_ in rt.resumed] == [last.name] * resumed
    assert rt.masters == []
