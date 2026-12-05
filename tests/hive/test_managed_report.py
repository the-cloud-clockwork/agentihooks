import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.codex_session.binding import CONNECTED
from scripts.hive import daemon, reports
from scripts.swarm import live_binding
from tests.swarm.test_managed_lifecycle import SLUG
from tests.swarm.test_managed_lifecycle import rig as rig

pytestmark = pytest.mark.feature("hive-departed-managed-name-recovery")


@pytest.fixture
def member(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from scripts.hive import registry
    from scripts.swarm import commands
    from scripts.swarm_v2.runtime import process

    monkeypatch.setattr("socket.gethostname", lambda: "current-pod")
    monkeypatch.setattr(commands, "hive_id", lambda: "owning-hive")
    monkeypatch.setattr(daemon.time, "time", lambda: 1300)
    monkeypatch.setattr(process, "started_ms", lambda: 900_001)
    rig.members = {"current-pod": {"heartbeat_at": 1_000_000}}
    monkeypatch.setattr(registry, "show", lambda *args: {"members": rig.members})
    rig.agent = replace(rig.agent, hive="owning-hive", started_at=900_000, launched_at=900_000)
    rig.store.put_agent(SLUG, rig.agent)
    rig.record = replace(rig.record, state=CONNECTED, host_id="departed-pod")
    rig.bindings.put(SLUG, rig.record)
    return rig


@pytest.mark.parametrize(
    ("host", "hive", "members", "valid", "kept"),
    [
        ("departed-pod", "owning-hive", ["current-pod"], True, False),
        ("current-pod", "owning-hive", ["current-pod"], True, True),
        ("other-pod", "owning-hive", ["current-pod", "other-pod"], True, True),
        ("other-pod", "other-hive", ["current-pod"], True, True),
        ("departed-pod", "owning-hive", [], True, True),
        ("", "owning-hive", ["current-pod"], True, True),
        ("departed-pod", "owning-hive", ["current-pod"], False, True),
    ],
)
def test_only_a_validated_departed_member_of_this_hive_loses_its_live_name(
    member: SimpleNamespace,
    host: str,
    hive: str,
    members: list[str],
    valid: bool,
    kept: bool,
) -> None:
    member.agent = replace(member.agent, hive=hive)
    member.store.put_agent(SLUG, member.agent)
    member.members.clear()
    member.members.update({name: {"heartbeat_at": 1_000_000} for name in members})
    member.bindings.put(
        SLUG,
        replace(member.record, host_id=host, execution_generation=member.agent.generation + int(not valid)),
    )

    report = daemon.execution_report(member.store.redis, "owning-hive", member.runner)

    assert (member.agent.name in report["names"]) is kept
    assert live_binding.server_alive(member.bindings.get(SLUG, member.agent.execution_id)) is not False


def test_a_departed_managed_member_releases_its_record_task_and_slot_within_two_passes(
    member: SimpleNamespace,
) -> None:
    from scripts.events import memory
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.hive import execution_events, registry
    from scripts.hub import lifecycle, reconciler
    from scripts.swarm import capacity

    agent = member.agent
    row = {"state": "claimed", "claimed_by": agent.name, "claim_generation": 1, "done": False}
    ledger = Mock()
    ledger.task.side_effect = lambda *args: dict(row)

    def update(*args: Any, **kwargs: Any) -> dict[str, Any]:
        row.update(args[2])
        return dict(row)

    ledger.update_task.side_effect = update
    member.store.claim(SLUG, agent.task, agent.name, 60000)
    report = daemon.execution_report(member.store.redis, agent.hive, member.runner)
    member.store.redis.sadd(registry.INDEX, agent.hive)
    member.store.redis.set(reports.key(agent.hive), json.dumps(report))
    bus = cast(Any, memory.open_bus(BusConfig()))
    returned = Mock()
    try:
        event = Envelope(
            id="managed-start",
            type="execution.started",
            swarm=SLUG,
            entity="execution",
            key=agent.execution_id,
            version=agent.generation,
            time=900_000,
            author=agent.hive,
            data={
                "name": agent.name,
                "task": agent.task,
                "hive": agent.hive,
                "claim_key": "claim",
                "claim_revision": 1,
                "task_generation": 1,
            },
        )
        execution_events.started(bus, event)
        bus.state("spoke-work").create("claim", json.dumps({"state": "started", "claim_revision": 1}).encode())
        life = lifecycle.Lifecycle(bus, member.store, ledger, release=returned)
        repair = reconciler.Reconciler(bus, store=member.store, lifecycle=life, clock=lambda: 1_300_000)

        repair.poll()
        repair.poll()

        assert member.store.execution_registry.get(SLUG, agent.execution_id).state == "finished"
        assert member.store.claimant(SLUG, agent.task) is None
        assert row["state"] == "open"
        assert row["claimed_by"] == ""
        assert capacity._busy(member.store.agents(SLUG))[agent.lane] == 0
        returned.assert_called_once()
    finally:
        bus.close()
