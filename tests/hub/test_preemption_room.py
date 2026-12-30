import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import admission, headroom, registry
from scripts.hub import preemption
from scripts.inbox.store import InboxStore
from scripts.storage.errors import NotPermitted
from scripts.swarm import lease, preempt, status
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
SLUG = "sw"
START = 1_000_000
CALM = {"cpus": 64, "load5": 0.0, "available_mb": 90_000, "total_mb": 100_000}


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """Two eng agents fill the hive anton while an urgent ci task waits in a ci lane that runs none of its two."""
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=4, max_ci=2, engine="events"))
    rows: dict[str, dict[str, Any]] = {
        "ranked": {"id": "ranked", "lane": "eng", "rank": "high", "state": "claimed"},
        "lower": {"id": "lower", "lane": "eng", "state": "claimed"},
        "fix": {"id": "fix", "lane": "ci", "rank": "urgent", "state": "open", "claimed_by": ""},
    }
    for number, task in enumerate(("ranked", "lower"), 1):
        name = store.next_name(SLUG, "eng", START)
        seat = f"eng-{number}@{SLUG}"
        store.start_execution(SLUG, AgentRecord(name, "eng", task, harness="claude", hive="anton", seat=seat))
        store.claim(SLUG, task, name, 600_000)
        rows[task]["claimed_by"] = name
    ledger: Any = SimpleNamespace(
        metadata=lambda slug: {"_meta": {"rev": 1}},
        state=lambda slug: {"tasks": list(rows.values()), "phases": [], "freezes": []},
    )
    now = SimpleNamespace(ms=START)
    from scripts.hive.orders import Orders
    from tests.hub.test_preemption_placement import work_answer

    monkeypatch.setattr(Orders, "command", lambda orders, hive, order: work_answer(order, now.ms))
    monkeypatch.setattr(lease, "now_ms", lambda store: now.ms)
    reactor = preemption.Preemption(store, ledger, clock=lambda: now.ms)
    found = SimpleNamespace(store=store, rows=rows, now=now, reactor=reactor, hives={}, readings={})
    join(found, "anton", max_agents=2)
    yield found
    store.redis.close()


def join(rig: SimpleNamespace, hive: str, reading: dict[str, Any] | None = None, **fields: Any) -> None:
    registry.register(rig.store.redis, hive, hive, ["/repo"])
    rig.hives[hive], rig.readings[hive] = fields, {**CALM, **(reading or {})}


def passes(rig: SimpleNamespace, count: int = 2) -> None:
    for _ in range(count):
        for hive, fields in rig.hives.items():
            registry.beat(rig.store.redis, hive, {"heartbeat_at": rig.now.ms, **fields})
            measured = {"pending": 0, "measured_at": rig.now.ms, **rig.readings[hive]}
            rig.store.redis.set(headroom.key(hive), json.dumps(measured))
        rig.reactor.poll()
        rig.now.ms += preemption.INTERVAL_MS


def asked(rig: SimpleNamespace) -> list[str]:
    inbox = InboxStore(rig.store.redis)
    return [
        agent.task
        for agent in rig.store.agents(SLUG)
        for item in inbox.open_items(agent.name)
        if item.ref.startswith(f"{preempt.REF}:fix:")
    ]


@pytest.mark.feature("hub-preemption-hive-room")
def test_an_urgent_task_below_its_lane_cap_asks_the_lowest_holder_of_the_full_hive(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    passes(rig, 1)
    assert asked(rig) == []
    passes(rig, 1)

    assert asked(rig) == ["lower"]
    (line,) = capsys.readouterr().err.splitlines()
    holder = rig.rows["lower"]["claimed_by"]
    assert line.startswith(f"hub: preemption swarm={SLUG}: asked {holder} to hand off task lower for urgent task fix ")
    lanes = json.loads(line.split(" decision=", 1)[1])["lanes"]
    assert lanes["ci"] == {"held": 0, "cap": 2} and lanes["eng"] == {"held": 2, "cap": 4}


@pytest.mark.feature("hub-preemption-hive-room")
@pytest.mark.parametrize(
    "reading",
    [{"cpus": 1, "load5": 2.0}, {"available_mb": 0}, {"disk_free_gb": 1, "disk_floor_gb": 50}],
    ids=["cpu", "memory", "disk"],
)
def test_a_hive_out_of_measured_room_counts_as_full(rig: SimpleNamespace, reading: dict[str, Any]) -> None:
    join(rig, "anton", reading, max_agents=9)
    passes(rig)

    assert asked(rig) == ["lower"]


@pytest.mark.feature("hub-preemption-hive-room")
@pytest.mark.parametrize(
    ("fields", "reading", "expected"),
    [
        ({"max_agents": 5}, {}, []),
        ({"max_agents": 0}, {}, ["lower"]),
        ({"max_agents": 5}, {"measured_at": 0}, []),
        ({"max_agents": 5, "excluded": ["ci"]}, {}, ["lower"]),
        ({"max_agents": 5, "draining": "yes"}, {}, ["lower"]),
        ({"max_agents": 5, "heartbeat_at": 1}, {}, ["lower"]),
    ],
    ids=["room", "full", "unread", "excludes the lane", "draining", "down"],
)
def test_nobody_is_asked_while_another_hive_that_admits_the_task_is_not_known_to_be_full(
    rig: SimpleNamespace, fields: dict[str, Any], reading: dict[str, Any], expected: list[str]
) -> None:
    join(rig, "spare", reading, **fields)
    passes(rig)

    assert asked(rig) == expected


@pytest.mark.feature("hub-preemption-hive-room")
def test_a_holder_on_a_full_hive_that_excludes_the_waiting_lane_is_never_asked(rig: SimpleNamespace) -> None:
    rig.hives["anton"]["excluded"] = ["ci"]
    join(rig, "spare", max_agents=0)
    passes(rig)

    assert asked(rig) == []


@pytest.mark.feature("hub-preemption-hive-room")
def test_nobody_is_asked_while_the_pending_admissions_of_a_hive_are_unreadable(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(admission, "pending", Mock(side_effect=NotPermitted("no access")))
    passes(rig)

    assert asked(rig) == []


@pytest.mark.feature("hub-preemption-hive-room")
def test_the_hives_are_read_once_for_every_urgent_task_of_a_pass_and_not_without_one(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = Mock(side_effect=status.readable_hives)
    monkeypatch.setattr(status, "readable_hives", read)
    rig.rows["more"] = {**rig.rows["fix"], "id": "more"}
    passes(rig, 1)
    assert read.call_count == 1
    for task in ("fix", "more"):
        rig.rows[task]["rank"] = "high"
    passes(rig, 1)
    assert read.call_count == 1
