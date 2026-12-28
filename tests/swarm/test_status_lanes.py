"""The status payload counts the unfinished tasks and the live agents of each swarm lane against its share."""

from typing import Any

import pytest

from scripts.swarm import commands, status
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble

INTENT = "Ship the page of the lanes"
LEDGER: dict[str, Any] = {
    "phases": [{"id": "p3", "swarm_lane": 3}],
    "tasks": [
        {"id": "plain", "state": "open"},
        {"id": "taken", "state": "claimed"},
        {"id": "needed", "state": "claimed"},
        {"id": "waiting", "state": "open", "swarm_lane": 2, "depends_on": ["needed"]},
        {"id": "third", "state": "blocked", "phase": "p3"},
        {"id": "gone", "state": "done", "swarm_lane": 2},
        {"id": "outside", "state": "open", "swarm_lane": 3, "out_of_scope": True},
    ],
}


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    made = RedisStore(StoreDouble())
    made.create(SwarmConfig("sw", "/repo", 1, 1, lane_intents={2: INTENT}))

    def names(_: HerdrRuntime) -> set[str]:
        return {agent.name for agent in made.agents("sw")} - {"gone"}

    monkeypatch.setattr(HerdrRuntime, "live_names", names)
    return made


def seat(store: RedisStore, *agents: tuple[str, str, str]) -> None:
    for name, lane, task in agents:
        store.put_agent("sw", AgentRecord(name, lane, task))


def lanes(store: RedisStore, ledger: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return status.status_report(store, "sw", ledger)["swarm_lanes"]


@pytest.mark.feature("swarm-lane-metrics")
def test_each_lane_counts_its_unfinished_tasks_in_scope_with_a_pulled_dependency(store: RedisStore) -> None:
    assert lanes(store, LEDGER) == {
        "1": {"tasks": 2, "agents": 0, "share": 0, "intent": ""},
        "2": {"tasks": 2, "agents": 0, "share": 0, "intent": INTENT},
        "3": {"tasks": 1, "agents": 0, "share": 0, "intent": ""},
    }


@pytest.mark.feature("swarm-lane-metrics")
def test_a_ledger_without_tasks_still_answers_three_lanes(store: RedisStore) -> None:
    empty = {"tasks": 0, "agents": 0, "share": 0}
    assert lanes(store, {"tasks": []}) == {
        "1": {**empty, "intent": ""},
        "2": {**empty, "intent": INTENT},
        "3": {**empty, "intent": ""},
    }


@pytest.mark.feature("swarm-lane-metrics")
def test_the_live_workers_of_every_role_count_in_the_lane_their_task_works_in(store: RedisStore) -> None:
    seat(
        store,
        ("engineer", "eng", "taken"),
        ("cicd", "ci", "needed"),
        ("planner", "plan", "third"),
        ("reviewer", "review", "waiting"),
        ("master", "master", "plain"),
        ("gone", "eng", "plain"),
        ("closing", "eng", "gone"),
    )
    store.put_agent("sw", AgentRecord("ended", "eng", "plain", state="ended"))
    assert {lane: row["agents"] for lane, row in lanes(store, LEDGER).items()} == {"1": 1, "2": 2, "3": 1}


@pytest.mark.parametrize(
    ("third", "shares"),
    [
        ({"state": "open"}, [6, 2, 2]),
        ({"state": "open", "depends_on": ["second"]}, [8, 2, 0]),
        ({"state": "open", "parked_on": ["second"]}, [8, 2, 0]),
        ({"state": "open", "depends_on": ["finished"]}, [6, 2, 2]),
        ({"state": "blocked"}, [8, 2, 0]),
        ({"state": "open", "out_of_scope": True}, [8, 2, 0]),
    ],
    ids=["ready", "waits on a task", "parked on a task", "its dependency is done", "blocked", "out of scope"],
)
@pytest.mark.feature("swarm-lane-metrics")
def test_the_share_splits_the_live_workers_over_the_lanes_with_ready_work(
    store: RedisStore, third: dict[str, Any], shares: list[int]
) -> None:
    held = [{"id": f"t{at}", "state": "claimed"} for at in range(10)]
    ready = [{"id": name, "state": "open", "lane": "eng", "swarm_lane": 2} for name in ("second", "second more")]
    ready += [{"id": name, "lane": "eng", "swarm_lane": 3, **third} for name in ("third", "third more")]
    seat(store, *((f"a{at}", "eng", f"t{at}") for at in range(10)))
    found = lanes(store, {"tasks": [*held, *ready, {"id": "finished", "state": "done"}]})
    assert [row["share"] for row in found.values()] == shares
    assert [row["agents"] for row in found.values()] == [10, 0, 0]


@pytest.mark.feature("swarm-lane-metrics")
def test_a_lane_with_an_agent_and_no_ready_work_keeps_its_share(store: RedisStore) -> None:
    seat(store, ("one", "eng", "taken"), ("two", "eng", "third"))
    assert [
        row["share"] for row in lanes(store, {**LEDGER, "tasks": [*LEDGER["tasks"][1:2], LEDGER["tasks"][4]]}).values()
    ] == [1, 0, 1]


@pytest.mark.feature("swarm-lane-metrics")
def test_the_weights_of_the_swarm_set_the_shares() -> None:
    config = SwarmConfig("sw", "/repo", 1, 1, lane_weights=[50, 0, 50])
    agents = [AgentRecord(f"a{at}", "eng", task) for at, task in enumerate(("taken", "third", "taken", "taken"))]
    ledger = {**LEDGER, "tasks": [*LEDGER["tasks"], {"id": "more", "state": "open", "lane": "eng", "phase": "p3"}]}
    assert [row["share"] for row in status.lane_rows(ledger, config, agents).values()] == [2, 0, 2]


@pytest.mark.feature("swarm-lane-metrics")
def test_the_page_reads_the_lanes_as_one_part_of_the_published_status(store: RedisStore) -> None:
    seat(store, ("engineer", "eng", "taken"))
    report = status.status_report(store, "sw", LEDGER)
    commands.publish(store, "sw", report, {})
    assert commands.part(store, "sw", "swarm_lanes") == {"swarm_lanes": report["swarm_lanes"]}
    assert commands.view(store, "sw")["swarm_lanes"] == report["swarm_lanes"]
