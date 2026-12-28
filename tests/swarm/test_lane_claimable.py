"""Only a task an agent may claim now gives its swarm lane a share or a turn, and one rule says who sets lanes."""

from typing import Any

import pytest

from scripts.inbox.seats import SeatRegistry
from scripts.swarm import capacity, change_class, cli, dispatcher, fresh_proof, readiness, status
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import slave_seats
from tests.swarm.test_lane_offers import SLUG, doc, lanes, offered, seated, store, task, view
from tests.swarm.test_master_clearance import MASTER, acting, swarm

__all__ = ["store", "swarm"]

pytestmark = pytest.mark.unit

FEATURE = {"change": "feature", "territory": ["scripts/swarm"]}
SECOND = "master@a1b2c3-0004"
SLAVE, OTHER_SLAVE = "slave@a1b2c3-0001", "slave@a1b2c3-0002"


@pytest.fixture(autouse=True)
def restricted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda *_: False)


def shares(third: dict[str, Any], agents: int = 10) -> list[int]:
    pairs = [task(name, 2) for name in ("second", "second more")]
    return owed([*pairs, *(task(name, 3, **third) for name in ("third", "third more"))], agents)


def owed(waiting: list[dict[str, Any]], *agents: int) -> list[int]:
    """The share of each lane while so many agents work in lane 1, 2 and 3 and the tasks ``waiting`` are open."""
    held = [
        task(f"held{lane}-{at}", lane, state="claimed") for lane, count in enumerate(agents, 1) for at in range(count)
    ]
    phases = [{"id": "p1"}, {"id": "p9", "title": "Later", "out_of_scope": True}]
    seats = [AgentRecord(f"agent on {row['id']}", "eng", row["id"]) for row in held]
    found = status.lane_rows({"tasks": [*held, *waiting], "phases": phases}, SwarmConfig(SLUG, "/repo", 1, 1), seats)
    return [row["share"] for row in found.values()]


@pytest.mark.feature("swarm-lane-metrics")
@pytest.mark.parametrize(
    ("waiting", "agents", "expected"),
    [
        (lanes(two=1), (10,), [9, 1, 0]),
        (
            [*lanes(two=1), *(task(f"feature{n}", 2, change="feature", territory=["scripts/swarm"]) for n in range(6))],
            (10,),
            [9, 1, 0],
        ),
        (lanes(two=1), (19, 1), [18, 2, 0]),
        (lanes(two=1, three=5), (10,), [7, 1, 2]),
        (lanes(one=9, two=9), (2, 8), [8, 2, 0]),
        ([], (10, 2), [10, 2, 0]),
    ],
    ids=[
        "one task",
        "one task beside held features",
        "an agent and a task",
        "the rest by weight",
        "enough work",
        "agents alone",
    ],
)
def test_a_lane_is_owed_no_more_seats_than_it_can_fill(
    waiting: list[dict[str, Any]], agents: tuple[int, ...], expected: list[int]
) -> None:
    assert owed(waiting, *agents) == expected


@pytest.mark.feature("swarm-lane-metrics")
@pytest.mark.parametrize(
    "third",
    [FEATURE, {"awaiting": "fresh", "fresh_check": "x"}, {"lane": "slave"}, {"merged_into": "second"}, {"phase": "p9"}],
    ids=["held feature", "fix waits for its release", "slave work", "merged", "phase out of scope"],
)
def test_a_lane_with_only_work_no_agent_may_claim_is_owed_no_seat(third: dict[str, Any]) -> None:
    assert shares({}) == [6, 2, 2]
    assert shares(third) == [8, 2, 0]


@pytest.mark.feature("swarm-lane-metrics")
def test_a_feature_the_restriction_lets_go_gives_its_lane_a_share(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda *_: True)
    assert shares(FEATURE) == [6, 2, 2]


@pytest.mark.feature("swarm-lane-metrics")
def test_no_task_is_judged_while_no_agent_works(monkeypatch: pytest.MonkeyPatch) -> None:
    def judged(*_: Any) -> bool:
        raise AssertionError

    monkeypatch.setattr(readiness, "claimable", judged)
    assert shares({}, agents=0) == [0, 0, 0]


@pytest.mark.feature("swarm-lane-offer-split")
def test_held_features_ahead_in_a_lane_take_no_turn_in_the_claim_order(store: RedisStore) -> None:  # noqa: F811
    features = [task(f"feature{n}", 2, **FEATURE) for n in range(4)]
    tasks = [*seated(store, 6), *features, *lanes(one=2, two=1)]
    expected = offered(view(store, tasks))
    assert expected == ["two1", "one1", "one2"]
    assert [row["id"] for row in capacity.ready_work(SLUG, store, doc(tasks))[1]["eng"]] == expected


@pytest.mark.feature("swarm-lane-offer-split")
@pytest.mark.parametrize(
    ("count", "fields", "owned"),
    [(4, {"workstation": True, "hive": "h2"}, False), (1, {}, True)],
    ids=["pinned to another hive", "held by an agent"],
)
def test_work_the_hub_does_not_offer_takes_no_turn_in_the_claim_order(
    store: RedisStore,  # noqa: F811
    count: int,
    fields: dict[str, Any],
    owned: bool,
) -> None:
    ahead, ready = [task(f"ahead{n}", 2, **fields) for n in range(count)], lanes(one=2, two=1)
    busy = seated(store, 6)
    held = [row["id"] for row in (*busy, *(ahead if owned else ()))]
    key = dispatcher.claim_key(store.config(SLUG), doc([*busy, *ahead, *ready]), held)
    assert key is not None
    assert [row["id"] for row in sorted(ready, key=key)] == ["two1", "one1", "one2"]


def slaves(found: Any) -> None:
    for name, seat in ((SLAVE, "slave"), (OTHER_SLAVE, "slave-2")):
        found.put_agent("demo", AgentRecord(name, "slave", "", seat=f"{seat}@demo"))
        SeatRegistry(found.redis).occupy(f"{seat}@demo", name, 1)


@pytest.mark.feature("swarm-lane-settings")
@pytest.mark.parametrize(
    ("name", "allowed"),
    [(MASTER, True), (SECOND, True), (SLAVE, True), (OTHER_SLAVE, False), ("engineer@a1b2c3-0002", False), ("", False)],
)
def test_a_master_and_the_slave_of_the_front_door_set_lanes(swarm: Any, name: str, allowed: bool) -> None:  # noqa: F811
    found, _ = swarm
    slaves(found)
    assert slave_seats.sets_lanes(name, lambda: found.redis) is allowed


@pytest.mark.feature("swarm-lane-settings")
@pytest.mark.parametrize("pair", ["lane-2-intent=Repair the runners", "lane-weights=50,30,20"])
def test_the_set_command_takes_the_slave_of_the_front_door_and_no_other(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    pair: str,
) -> None:
    found, _ = swarm
    slaves(found)
    before = found.config("demo")
    acting(monkeypatch, OTHER_SLAVE, "demo")
    assert cli.main(["demo", "set", pair]) == 1
    assert "only the operator, a master or the slave of the front door sets" in capsys.readouterr().err
    assert found.config("demo") == before
    acting(monkeypatch, SLAVE, "demo")
    assert cli.main(["demo", "set", pair]) == 0
    assert found.config("demo") != before


@pytest.mark.feature("swarm-lanes-claimable")
@pytest.mark.parametrize("fault", ["", "counts held work", "takes any slave", "takes no slave", "forgets the phase"])
def test_the_registered_check_passes_and_fails_once_a_rule_breaks(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from scripts.feature_checks import swarm_lanes_claimable
    from scripts.swarm_ledger.api import routes

    assert fresh_proof.CHECKS["swarm-lanes-claimable"] is swarm_lanes_claimable.answers
    if fault == "counts held work":
        monkeypatch.setattr(readiness, "claimable", lambda *_: True)
    if fault == "takes any slave":
        monkeypatch.setattr(slave_seats, "home_seat", lambda *_: "slave@probe")
    if fault == "takes no slave":
        monkeypatch.setattr(slave_seats, "home_seat", lambda *_: "")
    if fault == "forgets the phase":
        monkeypatch.setattr(routes, "row_lanes", lambda window, *_: {row["id"]: 1 for _, row in window})
    assert swarm_lanes_claimable.answers() is (fault == "")
