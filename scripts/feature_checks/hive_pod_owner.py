"""Live check that a hive pod leaves the stops and orders of an agent to the live sibling pod that owns it, settles them
once that pod is quiet, clears the fence of an agent once its pod is gone, resumes the agents of the pod it replaced in a
hive of one pod, and acts as the only pod of its hive while pod identity is switched off."""

import json
import os
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

HIVE, SWARM, AGENT, OWNER, READER = "probe", "probe", "engineer@probe-0001", "pod-0", "pod-1"
NOW = 1_793_166_000_000


def _acted(switch: str, quiet_ms: int) -> tuple[bool, bool]:
    """Whether the pod that does not run the agent ended it for a stop and carried out an order for it."""
    from scripts.events.envelope import Envelope
    from scripts.hive import execution_events, execution_stop, orders, pod_identity, registry
    from scripts.swarm.store import RedisStore

    members = {OWNER: {"heartbeat_at": NOW - quiet_ms}, READER: {"heartbeat_at": NOW}}
    data = {"name": AGENT, "hive": HIVE, "claim_key": "claim", pod_identity.FIELD: OWNER}
    started = Envelope(
        id="started",
        type="execution.started",
        swarm=SWARM,
        entity="execution",
        key="execution",
        version=1,
        time=NOW,
        author="probe",
        data=data,
    )
    order = orders.CommandOrder("nudge:execution:1", "nudge", SWARM, AGENT, "execution", 1, "go on")
    runtime, redis, bus = MagicMock(), MagicMock(), MagicMock()
    runtime.find.return_value = SimpleNamespace(ok=True, value=None)
    redis.xrange.return_value = [(f"{NOW}-0", {"order": json.dumps(asdict(order))})]
    redis.hget.return_value = None
    redis.hexists.return_value = False
    with (
        patch.dict(os.environ, {pod_identity.SETTING: switch}),
        patch.object(registry, "member_name", return_value=READER),
        patch.object(registry, "wall_ms", return_value=NOW),
        patch.object(registry, "show", return_value={"members": members}),
        patch.object(execution_stop, "started", return_value=started),
        patch.object(execution_stop, "ended", return_value=False),
        patch.object(execution_events, "report_exit") as exits,
        patch.object(RedisStore, "execution_or_none", return_value=SimpleNamespace(member=OWNER, generation=1)),
        patch.object(orders.Consumer, "command", return_value=orders.Ack(orders.DONE, {})) as command,
    ):
        stopper: Any = execution_stop.Stopper(bus, SWARM, HIVE, runtime)
        stopper.redis = redis
        stopper.handle(execution_stop.request(started, "probe", OWNER))
        orders.Consumer(redis, HIVE, runtime).poll_commands()
    return exits.called, command.called


def left_to_owner() -> bool:
    """Whether a live owner keeps its stops and orders, and a quiet one or the switch off leaves none waiting."""
    from scripts.hive import registry

    quiet = registry.LIVE_MS + 1
    return [_acted("true", 0), _acted("true", quiet), _acted("false", 0)] == [
        (False, False),
        (True, True),
        (True, True),
    ]


def _fence_left(switch: str, reader: str, slow: bool = False) -> list[bool]:
    """Whether the fence of an agent of the owner pod is still there at the first beat of ``reader`` and after ten quiet
    minutes of the owner, whose headroom reading stays fresh while it is only ``slow``."""
    from scripts.hive import daemon, headroom, parts, pod_identity, pod_owner, registry, reports
    from scripts.swarm import idle, master_move
    from scripts.swarm.store import RedisStore
    from scripts.swarm_v2.runtime.base import Outcome, Status, Unqualified

    clock, rows = [NOW], {"execution": json.dumps({"slug": SWARM})}
    reading = parts.key(headroom.key(HIVE), OWNER)

    def hgetall(key: str) -> dict[str, str]:
        return dict(rows) if key == master_move.fenced(HIVE) else {}

    def hdel(_key: str, execution: str) -> None:
        rows.pop(execution)

    def get(key: str) -> str | None:
        return json.dumps({"measured_at": clock[0]}) if slow and key == reading else None

    def show(*_: object) -> dict[str, Any]:
        return {"members": {reader: {"heartbeat_at": clock[0]}}}

    runtime: Any = MagicMock()
    runtime.find.return_value = SimpleNamespace(ok=True, value=None)
    runtime.terminate.return_value = Outcome("terminate", Status.REFUSED, "local", Unqualified.FOREIGN_NAMESPACE)
    runtime.reap.return_value = Outcome("reap", Status.OK, "local")
    redis: Any = MagicMock(hgetall=hgetall, hdel=hdel, get=get)
    left: list[bool] = []
    with (
        patch.dict(os.environ, {pod_identity.SETTING: switch}),
        patch.dict(pod_owner.QUIET, clear=True),
        patch.object(registry, "member_name", return_value=reader),
        patch.object(registry, "wall_ms", side_effect=lambda: clock[0]),
        patch.object(registry, "show", show),
        patch.object(RedisStore, "execution", return_value=SimpleNamespace(name=AGENT, member=OWNER)),
        patch.object(idle, "heartbeat", return_value=None),
    ):
        for _ in range(reports.LOST_MS // (registry.BEAT_SECONDS * 1000) + 1):
            daemon.fence(redis, HIVE, runtime)
            left.append(bool(rows))
            clock[0] += registry.BEAT_SECONDS * 1000
    return [left[0], left[-1]]


def gone_pod_fence() -> bool:
    """Whether the pod that stays clears the fence of a gone pod only after ten quiet minutes and never of a slow one, a
    pod back under its name clears its own at once, and the switch off leaves the fence."""
    return [
        _fence_left("true", READER),
        _fence_left("true", READER, slow=True),
        _fence_left("true", OWNER),
        _fence_left("false", READER),
    ] == [[True, False], [True, True], [False, False], [True, True]]


def _exit_reason(wanted: int) -> str | None:
    """The reason the hub gives the exit of an agent whose pod went quiet while the reader pod beats the hive."""
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.events.memory import open_bus
    from scripts.hive import pod_identity, presence, registry
    from scripts.hub.hive_loss import GAP_MS, HiveLoss

    claim = {"claim_key": "claim", "claim_revision": 1}
    data = {**claim, "name": AGENT, "task": "task", "hive": HIVE, pod_identity.FIELD: OWNER}
    started = Envelope("started", "execution.started", SWARM, "execution", "execution", 1, 0, HIVE, data)
    clock = [0]
    exits: list[Any] = []
    bus: Any = open_bus(BusConfig())

    def emit(_bus: Any, event: Any) -> None:
        exits.append(event)

    with (
        patch.dict(os.environ, {pod_identity.SETTING: "true"}),
        patch.object(registry, "show", return_value={registry.WANTED: wanted}),
        patch.object(HiveLoss, "_observe"),
        patch.object(HiveLoss, "_judged", return_value=True),
        patch.object(HiveLoss, "_report"),
    ):
        loss: Any = HiveLoss(bus, lambda: clock[0], MagicMock())
        loss._emit = emit
        bus.for_swarm(SWARM).state("spoke-work").create("claim", json.dumps({**claim, "state": "started"}).encode())
        loss.handle(started)
        for pod, at in ((OWNER, 0), (READER, presence.TTL_MS), (READER, presence.TTL_MS + GAP_MS)):
            clock[0] = at
            with patch.object(registry, "member_name", return_value=pod):
                presence.beat(bus, HIVE, at)
            loss.poll()
    bus.close()
    [exited] = exits
    reason: str | None = exited.data.get("reason")
    return reason


def _resumed(wanted: int, quiet_ms: int) -> bool:
    """Whether the reader pod reopens an agent the owner pod, silent for ``quiet_ms``, had."""
    from scripts.hive import orders, pod_identity, registry
    from scripts.swarm import expert_lineage
    from scripts.swarm.store import RedisStore, SwarmConfig
    from scripts.swarm_v2.runtime.base import Outcome, Status

    members = {OWNER: {"heartbeat_at": NOW - quiet_ms}, READER: {"heartbeat_at": NOW}}
    held = SimpleNamespace(name=AGENT, member=OWNER, lane="eng")
    runtime: Any = MagicMock()
    runtime.recover.return_value = Outcome("recover", Status.REFUSED, "local")
    with (
        patch.dict(os.environ, {pod_identity.SETTING: "true"}),
        patch.object(registry, "member_name", return_value=READER),
        patch.object(registry, "wall_ms", return_value=NOW),
        patch.object(registry, "show", return_value={registry.WANTED: wanted, "members": members}),
        patch.object(orders.Consumer, "_holding", return_value=held),
        patch.object(expert_lineage, "resumed", return_value=held),
        patch.object(RedisStore, "config", return_value=SwarmConfig(SWARM, ".", 1, 0)),
    ):
        order = orders.CommandOrder("resume:execution:1:1", "resume", SWARM, AGENT, "execution", 1, "go on")
        orders.Consumer(MagicMock(), HIVE, runtime).resume(order)
    return bool(runtime.recover.called)


def one_pod_resume() -> bool:
    """Whether the agent of a replaced pod exits without a reason and is reopened by the new pod in a hive of one pod
    only, and never while its own pod still beats."""
    from scripts.hive import registry
    from scripts.hub.hive_loss import REASON

    quiet = registry.LIVE_MS + 1
    return [_exit_reason(1), _exit_reason(2), _resumed(1, quiet), _resumed(2, quiet), _resumed(1, 0)] == [
        None,
        REASON,
        True,
        False,
        False,
    ]
