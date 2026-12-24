"""A reap pass judges finished agents whose session still runs first, then the agents an earlier cut pass left over."""

from typing import Any

import pytest

from scripts.swarm import tick
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.deadline import Deadline
from scripts.tick.steps import agents as agent_steps

pytestmark = pytest.mark.unit

SLUG = "sw"
NOW = 1_800_000_000_000
JUDGED_S = 10.0
PASS_S = 25.0
PER_PASS = 3


class Passes:
    """Reap passes that each judge three agents before their deadline; a judged agent stays recorded and running."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import fakeredis

        self.now, self.judged = 0.0, list[str]()
        self.live: set[str] = set()
        self.store = RedisStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
        self.store.create(SwarmConfig(SLUG, "/repo", max_eng=9, max_ci=1))
        monkeypatch.setattr(agent_steps, "_LEFT", {}, raising=False)
        monkeypatch.setattr(tick, "_reap_agent", self.judge)

    def live_names(self) -> set[str]:
        return set(self.live)

    def judge(self, judging: Any, agent: AgentRecord) -> list[str]:
        self.now += JUDGED_S
        self.judged.append(agent.name)
        return [f"judged {agent.name}"]

    def add(self, lane: str, names: list[str], state: str) -> None:
        for name in names:
            self.store.put_agent(SLUG, AgentRecord(name, lane, f"task-{name}", state=state))
            self.live.add(name)

    def run(self) -> list[str]:
        """Run one pass and return the names it judged."""
        self.judged = []
        deadline = Deadline(self.now + PASS_S, lambda: self.now)
        agent_steps._reap(SLUG, self.store, None, self, {}, NOW, deadline)
        return self.judged


@pytest.fixture
def passes(monkeypatch: pytest.MonkeyPatch) -> Passes:
    return Passes(monkeypatch)


@pytest.mark.feature("reap-finished-and-left-over-first")
def test_finished_planners_last_by_name_are_all_judged_after_two_cut_passes(passes: Passes) -> None:
    passes.add("eng", ["engineer-1", "engineer-2", "engineer-3", "engineer-4"], "working")
    planners = [f"planner-{number}" for number in range(1, 6)]
    passes.add("plan", planners, "finished")
    first, second = passes.run(), passes.run()
    assert (len(first), len(second)) == (PER_PASS, PER_PASS)
    assert set(planners) <= {*first, *second}
    assert second[:2] == [name for name in planners if name not in first]


@pytest.mark.feature("reap-finished-and-left-over-first")
def test_the_agents_a_cut_pass_left_over_come_first_in_the_next(passes: Passes) -> None:
    names = [f"engineer-{number}" for number in range(1, 6)]
    passes.add("eng", names, "working")
    assert passes.run() == names[:3]
    assert passes.run() == [*names[3:], names[0]]


@pytest.mark.feature("reap-finished-and-left-over-first")
def test_finished_masters_and_slaves_come_before_finished_workers_left_over(passes: Passes) -> None:
    planners = [f"planner-{number}" for number in range(1, 6)]
    passes.add("plan", planners, "finished")
    passes.run()
    passes.add("slave", ["slave-1"], "finished")
    assert passes.run() == ["slave-1", *planners[3:]]


@pytest.mark.feature("reap-finished-and-left-over-first")
def test_a_pass_that_reaches_every_agent_judges_each_once(passes: Passes) -> None:
    passes.add("eng", ["engineer-1", "engineer-2"], "working")
    passes.add("plan", ["planner-1"], "finished")
    assert passes.run() == ["planner-1", "engineer-1", "engineer-2"]
    assert passes.run() == ["planner-1", "engineer-1", "engineer-2"]
