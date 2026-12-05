import json
from dataclasses import asdict, replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.codex_session.binding import CONNECTED, RECORDS, BindingStore, TransportRecord
from scripts.hive import daemon, reports
from scripts.swarm import live_binding
from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord, RedisStore, SwarmConfig

SLUG = "fixture"


PUBLISH_HEADROOM = daemon.publish_headroom


@pytest.fixture
def member(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> SimpleNamespace:
    import fakeredis

    from scripts import terminate_agent
    from scripts.codex_session import protocol, supervisor
    from scripts.hive import registry
    from scripts.swarm import commands, runtime
    from scripts.swarm_v2.runtime import process

    monkeypatch.setattr("socket.gethostname", lambda: "current-pod")
    monkeypatch.setattr(commands, "hive_id", lambda: "owning-hive")
    monkeypatch.setattr(daemon.time, "time", lambda: 1300)
    monkeypatch.setattr(process, "started_ms", lambda: 900_001)
    members = {"current-pod": {"heartbeat_at": 1_300_000}}
    monkeypatch.setattr(registry, "show", lambda *args: {"members": members})
    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig(SLUG, "agentihooks", 1, 0))
    options = getattr(request, "param", {})
    agent = store.start_execution(
        SLUG,
        AgentRecord(
            store.next_name(SLUG, "eng"),
            "eng",
            "task",
            hive="owning-hive",
            harness="codex",
            seat=f"eng-1@{SLUG}",
            transport=options.get("transport", APP_SERVER_TRANSPORT),
            runtime_target=options.get("target", {}),
            started_at=900_000,
            launched_at=900_000,
        ),
    )
    bindings = BindingStore(store)
    record = bindings.reserve(
        SLUG,
        TransportRecord(
            agent.execution_id,
            agent.generation,
            agent.seat,
            agent.name,
            agent.task,
            "unix:///run/managed/server.sock",
            state=CONNECTED,
            host_id="departed-pod",
            server_pid=123,
            server_start_identity=456,
            thread_id="thread",
        ),
    )
    record = replace(record, state=CONNECTED)
    bindings.put(SLUG, record)
    connection = Mock()
    connection.request.return_value = {"thread": {"id": "thread", "turns": []}}
    monkeypatch.setattr(protocol, "connect", Mock(return_value=(connection, {})))
    monkeypatch.setattr(supervisor, "start_time", lambda pid: 456 if pid == 123 else None)
    monkeypatch.setattr(runtime, "connect", lambda: store)
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    monkeypatch.setattr(live_binding, "read", Mock(return_value={"process": True}))
    monkeypatch.setattr("scripts.herdr_panes.load", lambda environ: [])
    return SimpleNamespace(
        store=store,
        agent=agent,
        bindings=bindings,
        record=record,
        members=members,
        runner=runtime.HerdrRuntime(herdr=Mock()),
    )


@pytest.mark.parametrize(
    ("host", "hive", "members", "valid", "kept"),
    [
        ("departed-pod", "owning-hive", ["current-pod"], True, False),
        ("current-pod", "owning-hive", ["current-pod"], True, True),
        ("current-pod", "owning-hive", ["sibling-pod"], True, True),
        ("other-pod", "owning-hive", ["current-pod", "other-pod"], True, True),
        ("other-pod", "other-hive", ["current-pod"], True, True),
        ("departed-pod", "owning-hive", [], True, True),
        ("", "owning-hive", ["current-pod"], True, True),
        ("departed-pod", "owning-hive", ["current-pod"], False, True),
    ],
)
@pytest.mark.feature("hive-departed-managed-name-recovery")
def test_only_a_validated_departed_member_of_this_hive_loses_its_live_name(
    member: SimpleNamespace,
    host: str,
    hive: str,
    members: list[str],
    valid: bool,
    kept: bool,
) -> None:
    member.members.clear()
    member.members.update({name: {"heartbeat_at": 1_000_000} for name in members})
    record = replace(member.record, host_id=host, execution_generation=member.agent.generation + int(not valid))
    member.store.redis.hset(member.store.key(SLUG, RECORDS), record.execution_id, json.dumps(asdict(record)))

    report = daemon.execution_report(member.store.redis, hive, member.runner)

    assert (member.agent.name in report["names"]) is kept
    assert live_binding.server_alive(member.bindings.get(SLUG, member.agent.execution_id)) is not False


@pytest.mark.parametrize("member", [{"transport": ""}, {"target": {"host_id": "owning-hive"}}], indirect=True)
@pytest.mark.feature("hive-departed-managed-name-recovery")
def test_a_transport_cannot_remove_a_host_targeted_or_unmanaged_execution(
    member: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import terminate_agent
    from scripts.swarm.pane import PaneObservation

    monkeypatch.setattr(terminate_agent, "sessions", lambda: [SimpleNamespace(name=member.agent.name)])
    monkeypatch.setattr(member.runner, "bindings", Mock(return_value={}))
    monkeypatch.setattr(member.runner, "observe", Mock(return_value=PaneObservation("unknown")))
    monkeypatch.setattr(member.runner, "reported", Mock(return_value={}))
    monkeypatch.setattr(member.runner, "conversations", Mock(return_value={}))
    monkeypatch.setattr(daemon, "_pane_ids", lambda herdr: [])

    report = daemon.execution_report(member.store.redis, member.agent.hive, member.runner)

    assert member.agent.name in report["names"]


@pytest.mark.feature("hive-departed-managed-name-recovery")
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

        assert member.store.execution_registry.get(SLUG, agent.execution_id).state == "ended"
        assert member.store.claimant(SLUG, agent.task) is None
        assert row["state"] == "open"
        assert row["claimed_by"] == ""
        assert capacity._busy(member.store.agents(SLUG))[agent.lane] == 0
        returned.assert_called_once()
    finally:
        bus.close()


@pytest.mark.feature("hive-departed-managed-name-recovery")
def test_headroom_keeps_member_visible_while_beat_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    import fakeredis

    from scripts.hive import headroom, orders, registry

    client = fakeredis.FakeRedis(decode_responses=True)
    hive = "owning-hive"
    stop = threading.Event()
    now_ms = 0
    registry.register(client, hive, "hive", [])
    for name in ("current-pod", "sibling-pod"):
        registry.join(client, hive, name, now_ms)

    def advance(*_args: object, **_kwargs: object) -> None:
        nonlocal now_ms
        now_ms += 30_000
        registry.join(client, hive, "sibling-pod", now_ms)
        if now_ms > 120_000:
            stop.set()

    monkeypatch.setattr(daemon.time, "time", lambda: now_ms / 1000)
    monkeypatch.setattr(registry, "member_name", lambda: "current-pod")
    monkeypatch.setattr(headroom, "publish", Mock())
    monkeypatch.setattr(orders, "alive", Mock())
    monkeypatch.setattr(daemon, "refresh_ready", Mock())
    monkeypatch.setattr(daemon, "emit_presence", Mock())
    monkeypatch.setattr(daemon, "timer_state", lambda _: None)
    monkeypatch.setattr(daemon, "scheduled_wait", advance)

    PUBLISH_HEADROOM(client, client, hive, stop)

    row = registry.show(client, hive)
    assert row is not None
    assert set(row["members"]) == {"current-pod", "sibling-pod"}
    assert row["members"]["current-pod"]["heartbeat_at"] == 120_000
