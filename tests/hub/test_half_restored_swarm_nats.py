"""The hub leaves a swarm half restored on NATS records alone, and takes it up again once a restore ended whole."""

import json
from dataclasses import asdict
from unittest.mock import Mock

import pytest

from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.factory import open_bus
from scripts.hive import execution_events, execution_stop, presence
from scripts.hub import exit_holds, hive_loss, reconciler
from scripts.swarm import restore_parts
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.swarm.test_restore_parts_nats import end_part_way, exported
from tests.swarm.test_restore_parts_nats import records as records
from tests.swarm.test_restore_parts_nats import url as url
from tests.swarm.test_snapshot import catalog as catalog

T0 = 1_000_000


def lifecycle() -> Mock:
    """A lifecycle whose ledger answers that no agent holds a task."""
    found = Mock()
    found.ledger.tasks_where.return_value = []
    return found


def park_stop(store: RedisStore, slug: str) -> None:
    agent = AgentRecord("gone", "eng", "t9", execution_id="execution")
    held = json.dumps({"agent": asdict(agent), "reason": "ended", "forward": True})
    store.redis.hset(store.key(slug, reconciler.PENDING_STOPS), agent.execution_id, held)


@pytest.mark.feature("swarm-restore-lease")
def test_the_reconciler_sends_no_stop_of_a_half_restored_swarm(
    records: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, _ = exported(1)
    for slug in ("other", "sw"):
        records.create(SwarmConfig(slug, "/repo", 1, 1))
    end_part_way(records, state)
    for slug in ("other", "sw"):
        park_stop(records, slug)
    assert records.slugs() == ["other", "sw"]
    sent: list[str] = []

    def stop(_bus: object, slug: str, _agent: AgentRecord, _reason: str) -> str:
        sent.append(slug)
        return "sent"

    monkeypatch.setattr(execution_stop, "stop", stop)
    clock = Mock(return_value=T0)
    react = reconciler.Reconciler(open_bus(BusConfig(backend="memory")), records, lifecycle(), clock)
    react.poll()
    assert sent == ["other"]
    records.restore("sw", state)
    park_stop(records, "sw")
    clock.return_value += reconciler.INTERVAL_MS
    react.poll()
    assert sent == ["other", "sw"]


@pytest.mark.feature("swarm-restore-lease")
def test_the_reconciler_asks_for_a_restore_again_before_each_swarm(
    records: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, _ = exported(1)
    for slug in ("other", "sw"):
        records.create(SwarmConfig(slug, "/repo", 1, 1))
    park_stop(records, "other")
    sent: list[str] = []

    def stop(_bus: object, slug: str, _agent: AgentRecord, _reason: str) -> str:
        if not sent:
            end_part_way(records, state)
            park_stop(records, "sw")
        sent.append(slug)
        return "sent"

    monkeypatch.setattr(execution_stop, "stop", stop)
    reconciler.Reconciler(open_bus(BusConfig(backend="memory")), records, lifecycle(), Mock(return_value=T0)).poll()
    assert sent == ["other"]


@pytest.mark.feature("swarm-restore-lease")
def test_the_reconciler_asks_for_a_restore_again_before_each_execution(
    records: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    records.create(SwarmConfig("sw", "/repo", 1, 1))
    for number in (1, 2):
        agent = AgentRecord(f"engineer-{number}", "eng", f"t{number}", execution_id=f"execution-{number}", generation=1)
        records.redis.hset(records.key("sw", "executions"), agent.execution_id, json.dumps(asdict(agent)))
    seen: list[str] = []

    def start(_bus: object, slug: str, agent: AgentRecord) -> None:
        seen.append(agent.name)
        records.redis.set(records.key(slug, restore_parts.UNFINISHED), "")

    monkeypatch.setattr(reconciler, "_start", start)
    release = Mock()
    monkeypatch.setattr(exit_holds, "release_dropped", release)
    reconciler.Reconciler(open_bus(BusConfig(backend="memory")), records, lifecycle(), Mock(return_value=T0)).poll()
    assert len(seen) == 1
    release.assert_not_called()


@pytest.mark.feature("swarm-restore-lease")
def test_a_lost_hive_exits_no_execution_of_a_half_restored_swarm(
    records: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    exited: list[str] = []
    monkeypatch.setattr(execution_events, "emit", lambda _bus, event: exited.append(event.key))
    state, _ = exported(1)
    records.create(SwarmConfig("sw", "/repo", 1, 1))
    end_part_way(records, state)
    clock = Mock(return_value=T0)
    bus = open_bus(BusConfig(backend="memory"))
    loss = hive_loss.HiveLoss(bus, clock, records)
    presence.beat(bus, "hive-a", T0)
    bus.state("spoke-work").create("claim", json.dumps({"state": "started", "claim_revision": 1}).encode())
    data = {"claim_key": "claim", "claim_revision": 1, "hive": "hive-a", "name": "engineer", "task": "t1"}
    loss.handle(Envelope("start", "execution.started", "sw", "execution", "execution", 1, T0, "hive-a", data))

    def watch() -> None:
        for _ in range(2 * presence.HIVE_LOST_MS // hive_loss.GAP_MS):
            clock.return_value += hive_loss.GAP_MS
            loss.poll()

    watch()
    assert exited == []
    records.restore("sw", state)
    watch()
    assert exited == ["execution"]
