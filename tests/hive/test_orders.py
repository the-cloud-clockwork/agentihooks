import json
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest

pytestmark = pytest.mark.unit


@pytest.fixture
def setup(monkeypatch):
    from scripts.hive.orders import Consumer, LaunchOrder, Orders, carried
    from scripts.swarm import launch_check, lease
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
    from scripts.swarm.tick import Placed
    from scripts.swarm_v2.runtime.base import Outcome, Status
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("fixture", "agentihooks", 1, 0))
    held = lease.acquire(store, "fixture", "controller")
    agent = store.start_execution(
        "fixture",
        AgentRecord(
            store.next_name("fixture", "eng"),
            "eng",
            "task",
            seat="eng-1@fixture",
            state="launching",
            harness="codex",
            profile="engineer",
            account="account",
            hive="host",
            runtime_target={"host_id": "host"},
        ),
    )
    redis.set("prompt", json.dumps(carried("fixture", {"id": "task", "description": "launch this task"}, "opening")))
    order = LaunchOrder(
        "fixture",
        agent.execution_id,
        agent.generation,
        "engineer",
        "eng",
        "task",
        "account",
        "codex",
        "subscription",
        "prompt",
        held.epoch,
        lease.now_ms(store) + 60000,
        "host",
    )
    placed = Placed(
        "pane",
        "codex",
        "account",
        model="selected-model",
        effort="high",
        profile="engineer",
        profile_decision={"validation": {"pid": 12}},
        launched_at=1234,
        overlays=["tuner"],
        launch_timings={"harness_at": 1300},
    )
    monkeypatch.setattr(launch_check, "declared", lambda profile, worn=(): [f"{profile}-host", *worn])
    runtime = Mock()
    runtime.spawn.return_value = Outcome("spawn", Status.OK, "local", placed)
    runtime.namespace.return_value = "namespace"
    runtime.table.return_value = {12: SimpleNamespace(start_time=34)}
    return SimpleNamespace(
        redis=redis,
        store=store,
        held=held,
        agent=agent,
        order=order,
        runtime=runtime,
        orders=Orders(redis),
        consumer=Consumer(redis, "host", runtime),
    )


def test_order_ack_and_live_execution(setup):
    item = setup.orders.send("host", setup.order)
    assert setup.redis.xrange(setup.orders.stream("host"))[0][0] == item
    assert setup.consumer.poll() == 1
    ack = setup.orders.ack(setup.order)
    assert ack.status == "live"
    assert ack.failure == ""
    assert ack.target == {"host_id": "host", "process_namespace": "namespace", "pid": 12, "pid_start": 34}
    assert setup.store.execution("fixture", setup.agent.execution_id) == setup.agent
    placed = setup.runtime.spawn.return_value.value
    assert ack.execution == {
        "pane_id": placed.pane_id,
        "model": placed.model,
        "effort": placed.effort,
        "profile_decision": {**placed.profile_decision, "host_overlays": ["engineer-host", "tuner"]},
        "launched_at": 1234,
        "launch_timings": {"harness_at": 1300},
        "overlays": ["tuner"],
    }
    request = setup.runtime.spawn.call_args.args[0]
    assert request.name == setup.agent.name
    assert request.lane == "eng"
    assert request.task["description"] == "launch this task"
    assert request.task["controller_epoch"] == setup.held.epoch
    assert request.task["route_kind"] == "subscription"
    assert request.task["admitted_execution_id"] == setup.agent.execution_id
    assert request.config.lanes["eng"]["agent"] == "codex"
    assert request.config.lanes["eng"]["role"] == "engineer"
    config = setup.store.config("fixture")
    assert request.task["launch_assignment"] == {
        "profile": "engineer",
        "harness": "codex",
        "account": "account",
        "model": config.codex_model,
        "effort": config.effort_min,
        "overlays": [],
    }
    assert not setup.redis.xrange(setup.orders.stream("host"))


@pytest.mark.feature("remote-control-token-fallback-reason")
def test_a_hive_ack_carries_the_remote_control_its_launch_recorded(setup):
    from scripts.swarm_v2.runtime.base import Outcome, Status

    off = {"state": "off", "detail": "subscription token fallback"}
    placed = replace(setup.runtime.spawn.return_value.value, remote_control=off)
    setup.runtime.spawn.return_value = Outcome("spawn", Status.OK, "local", placed)
    setup.orders.send("host", setup.order)
    assert setup.consumer.poll() == 1
    assert setup.orders.ack(setup.order).execution["remote_control"] == off


@pytest.mark.parametrize(
    "field,value,failure", [("epoch", 0, "stale_epoch"), ("expires_at", 1, "expired"), ("generation", 9, "identity")]
)
def test_refusal_never_launches(setup, field, value, failure):
    order = replace(setup.order, **{field: value})
    setup.orders.send("host", order)
    assert setup.consumer.poll() == 1
    ack = setup.orders.ack(order)
    assert ack.status == "failed"
    assert ack.failure == failure
    assert ack.target == {}
    setup.runtime.spawn.assert_not_called()


def test_replay_returns_the_same_ack_without_another_launch(setup):
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    ack = setup.orders.ack(setup.order)
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    assert setup.orders.ack(setup.order) == ack
    setup.runtime.spawn.assert_called_once()
    setup.consumer.apply = Mock(side_effect=AssertionError("finished order was applied"))
    setup.orders.send("host", setup.order)
    setup.consumer.poll()


def test_crashed_launch_is_ambiguous_and_never_relaunched(setup):
    setup.runtime.spawn.side_effect = KeyboardInterrupt
    setup.orders.send("host", setup.order)
    with pytest.raises(KeyboardInterrupt):
        setup.consumer.poll()
    setup.runtime.spawn.side_effect = None
    setup.redis.hset(setup.orders.receipt(setup.order), "started", "1")
    setup.consumer.poll()
    ack = setup.orders.ack(setup.order)
    assert ack.status == "failed"
    assert ack.failure == "ambiguous"
    setup.runtime.spawn.assert_called_once()


@pytest.mark.feature("launch-order-receipt-outlives-order")
def test_a_launch_order_outliving_a_day_starts_once_after_a_crash_before_its_ack_and_an_aged_receipt(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive.orders import RECEIPT_SECONDS
    from scripts.swarm import lease

    sent = lease.now_ms(setup.store)
    now = [sent]
    monkeypatch.setattr(lease, "now_ms", lambda store: now[0])
    monkeypatch.setattr(lease, "require_epoch", lambda store, slug, epoch: None)
    order = replace(setup.order, expires_at=sent + 2 * RECEIPT_SECONDS * 1000)
    setup.orders.send("host", order)
    finish = setup.consumer.orders.finish
    monkeypatch.setattr(setup.consumer.orders, "finish", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        setup.consumer.poll()
    monkeypatch.setattr(setup.consumer.orders, "finish", finish)
    receipt = setup.orders.receipt(order)
    if 0 <= setup.redis.ttl(receipt) <= RECEIPT_SECONDS:
        setup.redis.delete(receipt)
    now[0] = sent + RECEIPT_SECONDS * 1000 + 1000
    setup.consumer.poll()
    setup.runtime.spawn.assert_called_once()
    assert setup.redis.hexists(receipt, "started")


def test_wrong_host_cannot_admit_execution(setup, capsys):
    from scripts.hive.orders import Consumer

    item = setup.orders.send("other", setup.order)
    Consumer(setup.redis, "other", setup.runtime).poll()
    assert capsys.readouterr().err == f"hive other dropped launch order {item}: identity\n"
    assert not setup.redis.xrange(setup.orders.stream("other"))
    assert setup.orders.ack(setup.order) is None
    assert not setup.redis.xrange(setup.orders.stream("other"))
    setup.runtime.spawn.assert_not_called()


def test_runtime_failure_is_typed(setup):
    from scripts.swarm_v2.runtime.base import Outcome, Status

    setup.runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", detail="no launch slot")
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    ack = setup.orders.ack(setup.order)
    assert ack.status == "failed"
    assert ack.target == {}
    assert ack.failure == "unavailable: no launch slot"


def test_missing_prompt_is_refused(setup):
    setup.redis.delete("prompt")
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    ack = setup.orders.ack(setup.order)
    assert ack.status == "failed"
    assert ack.target == {}
    assert ack.failure == "prompt"
    setup.runtime.spawn.assert_not_called()


def test_host_identity_is_immutable_after_process_binding(setup):
    from scripts.swarm.store import SwarmError

    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    live = setup.store.execution("fixture", setup.agent.execution_id)
    with pytest.raises(SwarmError, match="immutable"):
        setup.store.put_agent("fixture", replace(live, runtime_target={**live.runtime_target, "host_id": "other"}))


def test_daemon_consumes_orders_after_its_heartbeat(setup, monkeypatch):
    from scripts.hive import daemon
    from scripts.hive.orders import Consumer

    monkeypatch.setattr(
        daemon, "observe", lambda **kwargs: {"slots": {}, "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    )
    monkeypatch.setattr(daemon, "execution_report", lambda *args: {"names": [], "panes": {}, "executions": {}})
    local = Mock(return_value=setup.consumer)
    monkeypatch.setattr(Consumer, "local", local)
    monkeypatch.setattr(daemon.dispatch, "poll", lambda consumer: consumer.poll())
    setup.orders.send("host", setup.order)
    daemon.beat(setup.redis, "host")
    local.assert_called_once_with(setup.redis, "host")
    assert setup.orders.ack(setup.order).status == "live"


@pytest.mark.parametrize(
    "field,value",
    [
        ("lane", "ci"),
        ("task", "different"),
        ("harness", "claude"),
        ("profile", "qa"),
        ("slot", "other"),
        ("route_kind", "interactive"),
        ("execution_id", "unknown"),
    ],
)
def test_changed_order_identity_is_refused(setup, field, value):
    order = replace(setup.order, **{field: value})
    setup.orders.send("host", order)
    setup.consumer.poll()
    assert setup.orders.ack(order).failure == "identity"
    setup.runtime.spawn.assert_not_called()


@pytest.mark.parametrize("raw", ["not json", "[]", "{}", '{"id":"other"}'])
def test_unusable_prompt_is_refused(setup, raw):
    setup.redis.set("prompt", raw)
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    ack = setup.orders.ack(setup.order)
    assert ack.status == "failed"
    assert ack.target == {}
    assert ack.failure == "prompt"
    setup.runtime.spawn.assert_not_called()


def test_inflight_replay_never_publishes_a_failure_over_a_live_launch(setup):
    from scripts.hive.orders import Consumer

    original = setup.runtime.spawn.return_value

    def overlap(request):
        assert Consumer(setup.redis, "host", setup.runtime).poll() == 1
        assert setup.orders.ack(setup.order) is None
        return original

    setup.runtime.spawn.side_effect = overlap
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    assert setup.orders.ack(setup.order).status == "live"
    setup.runtime.spawn.assert_called_once()


def test_started_order_expires_at_its_deadline_without_relaunch(setup, monkeypatch):
    from scripts.swarm import lease

    setup.orders.send("host", setup.order)
    setup.redis.hset(setup.orders.receipt(setup.order), "started", str(setup.order.expires_at - 60000))
    monkeypatch.setattr(lease, "now_ms", lambda store: setup.order.expires_at)
    setup.consumer.poll()
    ack = setup.orders.ack(setup.order)
    assert ack.status == "failed"
    assert ack.failure == "expired"
    assert ack.target == {}
    setup.runtime.spawn.assert_not_called()


@pytest.mark.feature("unread-redis-keys")
def test_finish_keeps_the_first_ack_on_the_receipt_and_no_list_of_acks(setup):
    from scripts.hive.orders import Ack

    first = setup.orders.send("host", setup.order)
    live = Ack("live", {"host_id": "host"})
    setup.orders.finish("host", first, setup.order, live)
    second = setup.orders.send("host", setup.order)
    setup.orders.finish("host", second, setup.order, Ack("failed", {}, "expired"))
    assert setup.orders.ack(setup.order) == live
    assert not setup.redis.xrange(setup.orders.stream("host"))
    assert not setup.redis.exists(f"{setup.orders.stream('host')}:acks")


@pytest.mark.feature("unread-redis-keys")
@pytest.mark.parametrize("raw", ["not json", "{}", "[]"])
def test_malformed_delivery_is_dropped_and_does_not_block_the_stream(setup, raw, capsys):
    item = setup.redis.xadd(setup.orders.stream("host"), {"order": raw})
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    assert f"hive host dropped launch order {item}: invalid_order\n" in capsys.readouterr().err
    assert not setup.redis.exists(f"{setup.orders.stream('host')}:acks")
    assert not setup.redis.xrange(setup.orders.stream("host"))
    assert setup.orders.ack(setup.order).status == "live"


def test_missing_delivery_payload_is_dropped(setup, capsys):
    item = setup.redis.xadd(setup.orders.stream("host"), {"bad": "payload"})
    setup.consumer.poll()
    assert capsys.readouterr().err == f"hive host dropped launch order {item}: invalid_order\n"
    assert not setup.redis.xrange(setup.orders.stream("host"))


def test_a_delivery_redis_refuses_is_dropped_as_refused_and_leaves_the_stream(setup, monkeypatch, capsys):
    from redis.exceptions import NoPermissionError

    item = setup.orders.send("host", setup.order)

    def refuse(order):
        raise NoPermissionError("No permissions to access a key")

    monkeypatch.setattr(setup.consumer, "apply", refuse)
    assert setup.consumer.poll() == 1
    assert capsys.readouterr().err == f"hive host dropped launch order {item}: refused\n"
    assert not setup.redis.xrange(setup.orders.stream("host"))


def test_a_refused_receipt_write_for_an_acknowledged_order_still_leaves_the_stream(setup, monkeypatch, capsys):
    from redis.exceptions import NoPermissionError

    from scripts.hive.orders import Ack

    item = setup.orders.send("host", setup.order)
    setup.redis.hset(setup.orders.receipt(setup.order), "ack", json.dumps(asdict(Ack("live", {"host_id": "host"}))))

    def refuse(hive, entry, order, ack):
        raise NoPermissionError("No permissions to access a key")

    monkeypatch.setattr(setup.consumer.orders, "finish", refuse)
    assert setup.consumer.poll() == 1
    assert capsys.readouterr().err == f"hive host dropped launch order {item}: refused\n"
    assert not setup.redis.xrange(setup.orders.stream("host"))


@pytest.mark.parametrize("field,value", [("harness", "claude"), ("profile", "qa"), ("account", "other")])
def test_runtime_substitution_is_refused_and_terminated(setup, field, value):
    placed = setup.runtime.spawn.return_value.value
    setup.runtime.spawn.return_value = replace(
        setup.runtime.spawn.return_value, value=replace(placed, **{field: value})
    )
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    assert setup.orders.ack(setup.order).failure == "identity"
    stopped = setup.runtime.terminate.call_args.args[0]
    assert stopped.execution_id == setup.agent.execution_id
    assert stopped.runtime_target == setup.orders.ack(setup.order).target
    assert setup.orders.ack(setup.order).status == "failed"
    setup.runtime.terminate.assert_called_once()


@pytest.mark.parametrize(
    "changed",
    [
        {},
        {"account": ""},
        {"harness": "codex"},
        {"profile": "qa"},
        {"placement": "open"},
        {"profile_decision": {"validation": {"pid": 12, "account": "other"}}},
    ],
)
def test_only_an_authorized_native_master_may_acknowledge_a_token_account(setup, monkeypatch, changed):
    from scripts import master_claude_login
    from scripts.swarm_v2.runtime.base import Outcome, Status

    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    agent = replace(setup.agent, lane="master", profile="master", harness="claude", seat="master@fixture")
    order = replace(setup.order, lane="master", profile="master", harness="claude", route_kind="master-login")
    placed = replace(
        setup.runtime.spawn.return_value.value,
        **{
            "harness": "claude",
            "profile": "master",
            "account": "token-account",
            "placement": "fallback",
            "profile_decision": {"validation": {"pid": 12, "account": "token-account"}},
            **changed,
        },
    )
    setup.runtime.spawn.return_value = Outcome("spawn", Status.OK, "local", placed)
    ack = setup.consumer.launch(order, agent, {"id": order.task})
    if changed:
        assert ack.failure == "identity"
        setup.runtime.terminate.assert_called_once()
    else:
        assert ack.status == "live"
        assert ack.execution["account"] == "token-account"
        assert ack.execution["placement"] == "fallback"


def test_a_private_master_may_resolve_an_initially_unknown_native_account(setup, monkeypatch):
    from scripts import master_claude_login
    from scripts.swarm_v2.runtime.base import Outcome, Status

    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    agent = replace(setup.agent, lane="master", profile="master", harness="claude", account="", seat="master@fixture")
    order = replace(setup.order, lane="master", profile="master", harness="claude", slot="", route_kind="master-login")
    placed = replace(
        setup.runtime.spawn.return_value.value,
        harness="claude",
        profile="master",
        account="native-account",
        placement="forced",
        profile_decision={"validation": {"pid": 12, "account": "native-account"}},
    )
    setup.runtime.spawn.return_value = Outcome("spawn", Status.OK, "local", placed)
    ack = setup.consumer.launch(order, agent, {"id": order.task})
    assert ack.status == "live"
    assert ack.execution["account"] == "native-account"
    assert ack.execution["placement"] == "forced"


def test_launch_that_crosses_expiry_is_terminated(setup, monkeypatch):
    from scripts.swarm import lease

    original = setup.runtime.spawn.return_value

    def delayed(request):
        monkeypatch.setattr(lease, "now_ms", lambda store: setup.order.expires_at)
        return original

    setup.runtime.spawn.side_effect = delayed
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    ack = setup.orders.ack(setup.order)
    assert ack.status == "failed"
    assert ack.failure == "expired"
    stopped = setup.runtime.terminate.call_args.args[0]
    assert stopped.execution_id == setup.agent.execution_id
    assert stopped.runtime_target == setup.orders.ack(setup.order).target
    assert setup.orders.ack(setup.order).status == "failed"
    setup.runtime.terminate.assert_called_once()


def test_queued_orders_with_full_length_launches_all_acknowledge_live_inside_their_lifetime(setup, monkeypatch):
    from scripts import init_agent
    from scripts.hive import launch, orders
    from scripts.hive.orders import LaunchOrder, carried
    from scripts.swarm import lease
    from scripts.swarm.store import AgentRecord

    monkeypatch.setattr(lease, "ttl_ms", lambda: 3_600_000)
    lease.renew(setup.store, "fixture", setup.held)
    sent = lease.now_ms(setup.store)
    now = [sent]
    monkeypatch.setattr(lease, "now_ms", lambda store: now[0])
    monkeypatch.setattr(orders, "time", SimpleNamespace(time=lambda: now[0] / 1000), raising=False)
    original = setup.runtime.spawn.return_value

    def full_length_launch(request):
        until = request.task.get("launch_until_ms")
        granted = (
            init_agent.LAUNCH_DEADLINE_S
            if until is None
            else min(init_agent.LAUNCH_DEADLINE_S, (until - now[0]) / 1000)
        )
        now[0] += int(granted * 1000)
        return original

    setup.runtime.spawn.side_effect = full_length_launch
    queued = []
    for index in range(4):
        agent = setup.store.start_execution(
            "fixture",
            AgentRecord(
                setup.store.next_name("fixture", "eng"),
                "eng",
                f"task-{index}",
                seat=f"eng-{index + 2}@fixture",
                state="launching",
                harness="codex",
                profile="engineer",
                account="account",
                hive="host",
                runtime_target={"host_id": "host"},
            ),
        )
        setup.redis.set(f"prompt-{index}", json.dumps(carried("fixture", {"id": f"task-{index}"}, "opening")))
        order = LaunchOrder(
            "fixture",
            agent.execution_id,
            agent.generation,
            "engineer",
            "eng",
            f"task-{index}",
            "account",
            "codex",
            "subscription",
            f"prompt-{index}",
            setup.held.epoch,
            sent + launch.TTL_MS,
            "host",
        )
        queued.append((setup.orders.send("host", order), order))
    for (item, order), started in zip(queued, (0, 15000, 40000, 90000)):
        now[0] = sent + started
        setup.consumer.consume(item, {"order": json.dumps(asdict(order))})
    acks = [setup.orders.ack(order) for _, order in queued]
    assert [(ack.status, ack.failure) for ack in acks] == [("live", "")] * 4
    setup.runtime.terminate.assert_not_called()


def test_the_launch_ends_on_the_hive_clock_an_acknowledgement_margin_before_the_order_expires(setup, monkeypatch):
    from scripts.hive import orders
    from scripts.swarm import lease

    monkeypatch.setattr(lease, "now_ms", lambda store: 1_000_000)
    monkeypatch.setattr(orders, "time", SimpleNamespace(time=lambda: 5_000.0))
    order = replace(setup.order, expires_at=1_300_000)
    setup.orders.send("host", order)
    setup.consumer.poll()
    assert setup.runtime.spawn.call_args.args[0].task["launch_until_ms"] == 5_270_000
    assert orders.ACK_MARGIN_MS == 30000


@pytest.mark.parametrize(("left", "status"), [(30000, "failed"), (30001, "live")])
def test_an_order_without_room_for_its_acknowledgement_expires_before_spawn(setup, monkeypatch, left, status):
    from scripts.swarm import lease

    monkeypatch.setattr(lease, "now_ms", lambda store: 1_000_000)
    order = replace(setup.order, expires_at=1_000_000 + left)
    ack = setup.consumer.apply(order)
    assert (ack.status, ack.failure) == (status, "expired" if status == "failed" else "")
    assert setup.runtime.spawn.called is (status == "live")


def test_epoch_takeover_during_launch_refuses_live_admission(setup, monkeypatch):
    from scripts.swarm import lease
    from scripts.swarm.store import SwarmError

    original = setup.runtime.spawn.return_value

    def takeover(request):
        monkeypatch.setattr(lease, "require_epoch", Mock(side_effect=SwarmError("stale")))
        return original

    setup.runtime.spawn.side_effect = takeover
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    assert setup.orders.ack(setup.order).failure == "refused"
    stopped = setup.runtime.terminate.call_args.args[0]
    assert stopped.execution_id == setup.agent.execution_id
    assert stopped.runtime_target == setup.orders.ack(setup.order).target
    assert setup.orders.ack(setup.order).status == "failed"
    setup.runtime.terminate.assert_called_once()


@pytest.mark.parametrize("pid,table", [(None, {12: SimpleNamespace(start_time=34)}), (12, {})])
def test_unqualified_process_after_spawn_is_reported_ambiguous(setup, pid, table):
    placed = replace(setup.runtime.spawn.return_value.value, profile_decision={"validation": {"pid": pid}})
    setup.runtime.spawn.return_value = replace(setup.runtime.spawn.return_value, value=placed)
    setup.runtime.table.return_value = table
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    ack = setup.orders.ack(setup.order)
    assert ack.status == "failed"
    assert ack.failure == "ambiguous"
    assert ack.target == {"host_id": "host"}
    assert setup.store.execution("fixture", setup.agent.execution_id).state == "launching"


def test_failed_cleanup_is_reported_ambiguous(setup):
    from scripts.swarm_v2.runtime.base import Outcome, Status

    placed = replace(setup.runtime.spawn.return_value.value, profile="qa")
    setup.runtime.spawn.return_value = replace(setup.runtime.spawn.return_value, value=placed)
    setup.runtime.terminate.return_value = Outcome("terminate", Status.REFUSED, "local")
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    ack = setup.orders.ack(setup.order)
    assert ack.status == "failed"
    assert ack.failure == "ambiguous"
    stopped = setup.runtime.terminate.call_args.args[0]
    assert stopped.execution_id == setup.agent.execution_id
    assert stopped.runtime_target == setup.orders.ack(setup.order).target
    assert setup.orders.ack(setup.order).status == "failed"
    setup.runtime.terminate.assert_called_once()


def test_local_consumer_uses_the_selected_hive_and_runtime(setup, monkeypatch):
    from scripts.hive.orders import Consumer
    from scripts.swarm import runtime
    from scripts.swarm_v2.runtime import local

    herdr = Mock()
    adapter = Mock()
    monkeypatch.setattr(runtime, "HerdrRuntime", Mock(return_value=herdr))
    constructor = Mock(return_value=adapter)
    monkeypatch.setattr(local, "LocalHerdrRuntime", constructor)
    consumer = Consumer.local(setup.redis, "selected-host")
    assert consumer.hive == "selected-host"
    assert consumer.store.redis is setup.redis
    assert consumer.runtime is adapter
    constructor.assert_called_once_with(herdr)


@pytest.mark.feature("hub-hive-one-claude-cap")
def test_the_local_order_consumer_spawns_on_the_worker_claude_cap(setup: SimpleNamespace) -> None:
    from scripts.hive.orders import Consumer
    from scripts.swarm import capacity

    consumer = Consumer.local(setup.redis, "selected-host")

    assert consumer.runtime.herdr.quota_accounts is capacity.worker_accounts


def test_order_keys_isolate_hives_and_execution_receipts(setup):
    from scripts.hive import registry

    assert setup.orders.stream("host") == f"{registry.key('host')}:orders"
    assert setup.orders.stream("other") != setup.orders.stream("host")
    assert setup.orders.receipt(replace(setup.order, slug="other")) != setup.orders.receipt(setup.order)
    assert setup.orders.store.redis is setup.redis
    assert setup.orders.receipt(replace(setup.order, hive="other")) != setup.orders.receipt(setup.order)
    assert setup.orders.receipt(setup.order) == (
        f"{registry.key('host')}:launch-orders:fixture:{setup.order.execution_id}:{setup.order.generation}"
    )


def test_poll_consumes_only_a_bounded_batch(setup):
    for _ in range(33):
        setup.redis.xadd(setup.orders.stream("host"), {"order": "invalid"})
    assert setup.consumer.poll() == 32
    assert len(setup.redis.xrange(setup.orders.stream("host"))) == 1


@pytest.mark.parametrize("elapsed,expected", [(299999, None), (300000, "ambiguous"), (300001, "ambiguous")])
def test_interrupted_launch_waits_then_fails_at_the_deadline(setup, monkeypatch, elapsed, expected):
    from scripts.hive.orders import Ack
    from scripts.swarm import lease

    setup.redis.hset(setup.orders.receipt(setup.order), "started", "1000000")
    order = replace(setup.order, expires_at=2000000)
    monkeypatch.setattr(lease, "now_ms", lambda store: 1000000 + elapsed)
    ack = setup.consumer.apply(order)
    assert ack == (None if expected is None else Ack("failed", {}, expected))
    setup.runtime.spawn.assert_not_called()


def test_new_order_expires_at_its_exact_deadline(setup, monkeypatch):
    from scripts.hive.orders import Ack
    from scripts.swarm import lease

    monkeypatch.setattr(lease, "now_ms", lambda store: setup.order.expires_at)
    assert setup.consumer.apply(setup.order) == Ack("failed", {}, "expired")
    setup.runtime.spawn.assert_not_called()


def test_launch_claim_retains_the_server_timestamp(setup, monkeypatch):
    from scripts.swarm import lease

    now = setup.order.expires_at - 10000
    monkeypatch.setattr(lease, "now_ms", lambda store: now)
    setup.consumer.apply(setup.order)
    assert setup.redis.hget(setup.orders.receipt(setup.order), "started") == str(now)


def test_launch_refusal_has_a_typed_empty_target(setup):
    from scripts.hive.orders import Ack
    from scripts.swarm.store import SwarmError

    setup.runtime.spawn.side_effect = SwarmError("refused by runtime")
    assert setup.consumer.apply(setup.order) == Ack("failed", {}, "refused")


@pytest.mark.parametrize("occupant", [None, "replacement"])
def test_replaced_execution_is_refused_before_spawn(setup, monkeypatch, occupant):
    from scripts.swarm.store import SwarmError

    current = {} if occupant is None else {setup.agent.seat: replace(setup.agent, execution_id=occupant)}
    monkeypatch.setattr(setup.consumer.store.execution_registry, "occupants", lambda slug: current)
    with pytest.raises(SwarmError, match="^launch order names a replaced execution$"):
        setup.consumer.identity(setup.order, setup.agent)
    setup.runtime.spawn.assert_not_called()


def test_mismatched_admission_reports_the_identity_refusal(setup):
    from scripts.swarm.store import SwarmError

    with pytest.raises(SwarmError, match="^launch order does not match the admitted execution$"):
        setup.consumer.identity(replace(setup.order, generation=9), setup.agent)


def _outside(redis, prefix):
    readers = {
        "string": redis.get,
        "hash": redis.hgetall,
        "list": lambda key: redis.lrange(key, 0, -1),
        "set": redis.smembers,
        "zset": lambda key: redis.zrange(key, 0, -1, withscores=True),
        "stream": redis.xrange,
    }
    return {key: readers[redis.type(key)](key) for key in redis.keys("*") if not key.startswith(prefix)}


def test_a_joined_hive_applies_a_launch_order_writing_only_its_own_keys(setup):
    from scripts.hive import registry

    setup.orders.send("host", setup.order)
    before = _outside(setup.redis, registry.key("host"))
    assert setup.consumer.poll() == 1
    assert _outside(setup.redis, registry.key("host")) == before
    ack = setup.orders.ack(setup.order)
    assert ack.status == "live"
    assert ack.target == {"host_id": "host", "process_namespace": "namespace", "pid": 12, "pid_start": 34}
    assert ack.execution == {
        "pane_id": "pane",
        "model": "selected-model",
        "effort": "high",
        "profile_decision": {"validation": {"pid": 12}, "host_overlays": ["engineer-host", "tuner"]},
        "launched_at": 1234,
        "launch_timings": {"harness_at": 1300},
        "overlays": ["tuner"],
    }


def test_a_joined_hive_acknowledges_an_unknown_execution_when_redis_denies_the_conflict_count(setup, monkeypatch):
    from redis.exceptions import NoPermissionError

    from scripts.hive.orders import Ack

    def denied(*args, **kwargs):
        raise NoPermissionError("No permissions to access a key")

    order = replace(setup.order, execution_id="unknown")
    setup.orders.send("host", order)
    monkeypatch.setattr(setup.redis, "incr", denied)
    assert setup.consumer.poll() == 1
    assert setup.orders.ack(order) == Ack("failed", {}, "identity")
    setup.runtime.spawn.assert_not_called()


def test_a_refused_launch_terminates_the_placed_pane_and_process(setup):
    placed = setup.runtime.spawn.return_value.value
    setup.runtime.spawn.return_value = replace(setup.runtime.spawn.return_value, value=replace(placed, profile="qa"))
    setup.orders.send("host", setup.order)
    setup.consumer.poll()
    stopped = setup.runtime.terminate.call_args.args[0]
    assert stopped.runtime_target == {"host_id": "host", "process_namespace": "namespace", "pid": 12, "pid_start": 34}
    assert stopped.pane_id == "pane"


def test_an_order_for_another_hive_does_not_hold_back_the_rest_of_the_batch(setup, capsys):
    stray = setup.orders.send("host", replace(setup.order, hive="other"))
    setup.orders.send("host", setup.order)
    assert setup.consumer.poll() == 2
    assert f"hive host dropped launch order {stray}: identity\n" in capsys.readouterr().err
    assert setup.orders.ack(setup.order).status == "live"
    assert not setup.redis.xrange(setup.orders.stream("host"))


@pytest.mark.parametrize(
    "agent_model,agent_effort,lane_model,expected_model,expected_effort",
    [
        ("agent-model", "xhigh", "lane-model", "agent-model", "xhigh"),
        ("", "", "lane-model", "lane-model", "medium"),
    ],
)
def test_launch_keeps_lane_settings_and_selected_assignment(
    setup: SimpleNamespace,
    agent_model: str,
    agent_effort: str,
    lane_model: str,
    expected_model: str,
    expected_effort: str,
) -> None:
    agent = replace(setup.agent, model=agent_model, effort=agent_effort)
    setup.store.execution_registry.update("fixture", agent)
    config = setup.store.config("fixture")
    lane = {**config.lanes.get("eng", {}), "model": lane_model, "setting": "retained"}
    with patch("scripts.swarm.model_catalog.catalog", return_value={"claude": [{"model": lane_model}], "codex": []}):
        setup.store.update("fixture", lanes={**config.lanes, "eng": lane})
    setup.consumer.apply(setup.order)
    request = setup.runtime.spawn.call_args.args[0]
    assert request.config.lanes["eng"] == {**lane, "agent": "codex", "role": "engineer"}
    assert request.task["launch_assignment"] == {
        "profile": "engineer",
        "harness": "codex",
        "account": "account",
        "model": expected_model,
        "effort": expected_effort,
        "overlays": [],
    }


@pytest.mark.feature("review-lane-spawn")
def test_a_hive_order_launches_a_review_seat_with_the_reviewer_profile(setup: SimpleNamespace) -> None:
    from scripts.hive.orders import carried
    from scripts.swarm.store import AgentRecord

    agent = setup.store.start_execution(
        "fixture",
        AgentRecord(
            setup.store.next_name("fixture", "review"),
            "review",
            "review-task",
            seat="review-1@fixture",
            state="launching",
            harness="codex",
            profile="reviewer",
            account="account",
            hive="host",
            runtime_target={"host_id": "host"},
        ),
    )
    setup.redis.set("review-prompt", json.dumps(carried("fixture", {"id": "review-task"}, "opening")))
    order = replace(
        setup.order,
        execution_id=agent.execution_id,
        generation=agent.generation,
        profile="reviewer",
        lane="review",
        task="review-task",
        prompt_ref="review-prompt",
    )
    setup.consumer.apply(order)
    request = setup.runtime.spawn.call_args.args[0]
    assert (request.lane, request.config.lanes["review"]["role"]) == ("review", "reviewer")
    assert request.task["launch_assignment"]["profile"] == "reviewer"


@pytest.mark.feature("launch-model-suits-harness")
@pytest.mark.parametrize(
    ("harness", "lane_model", "field"),
    [
        ("codex", "opus", "codex_model"),
        ("codex", "claude-opus-5-5", "codex_model"),
        ("claude", "gpt-6.1-sol", "claude_model"),
    ],
)
def test_a_hive_order_never_launches_the_other_harness_lane_model(
    setup: SimpleNamespace, harness: str, lane_model: str, field: str
) -> None:
    agent = replace(setup.agent, harness=harness, model="", effort="")
    setup.store.execution_registry.update("fixture", agent)
    config = setup.store.config("fixture")
    with patch("scripts.swarm.model_catalog.catalog", return_value={"claude": [{"model": lane_model}], "codex": []}):
        setup.store.update("fixture", lanes={**config.lanes, "eng": {"model": lane_model}})
    setup.consumer.apply(replace(setup.order, harness=harness))
    assignment = setup.runtime.spawn.call_args.args[0].task["launch_assignment"]
    assert (assignment["harness"], assignment["model"]) == (harness, getattr(config, field))


@pytest.mark.feature("launch-model-suits-harness")
def test_a_hive_order_keeps_a_lane_model_its_harness_runs(setup: SimpleNamespace) -> None:
    agent = replace(setup.agent, harness="claude", model="", effort="")
    setup.store.execution_registry.update("fixture", agent)
    config = setup.store.config("fixture")
    with patch("scripts.swarm.model_catalog.catalog", return_value={"claude": [{"model": "fable"}], "codex": []}):
        setup.store.update("fixture", lanes={**config.lanes, "eng": {"model": "fable"}})
    setup.consumer.apply(replace(setup.order, harness="claude"))
    assert setup.runtime.spawn.call_args.args[0].task["launch_assignment"]["model"] == "fable"


@pytest.mark.feature("master-model-setting")
@pytest.mark.parametrize(
    ("harness", "recorded", "master_model", "launched"),
    [
        ("claude", "", "auto", "fable"),
        ("claude", "opus", "auto", "fable"),
        ("claude", "", "sonnet", "sonnet"),
        ("codex", "", "sonnet", "gpt-6.1-sol"),
        ("claude", "", "gpt-6.1-sol", "fable"),
    ],
)
def test_a_hive_master_launch_falls_back_to_the_master_model_never_the_worker_model(
    setup: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    recorded: str,
    master_model: str,
    launched: str,
) -> None:
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    agent = replace(
        setup.agent,
        lane="master",
        profile="master",
        harness=harness,
        model=recorded,
        effort="",
        seat="master-2@fixture",
    )
    config = setup.store.config("fixture")
    with patch("scripts.swarm.model_catalog.catalog", return_value={"claude": [{"model": master_model}], "codex": []}):
        setup.store.update("fixture", lanes={**config.lanes, "master": {"model": master_model}})
    order = replace(setup.order, lane="master", profile="master", harness=harness, task="master")
    setup.consumer.launch(order, agent, {"id": order.task})
    assert setup.runtime.spawn.call_args.args[0].task["launch_assignment"]["model"] == launched


@pytest.mark.feature("hosted-overlay-on-hive")
def test_the_member_resolves_the_overlays_on_its_own_bundle_into_the_launch_assignment(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.targets import _common
    from tests.swarm.overlay_installer import installer

    monkeypatch.setattr(_common, "_install_module", installer(tmp_path, ("frontend",)))
    setup.store.update("fixture", overlays={"engineer": ["frontend"]})
    ack = setup.consumer.apply(setup.order)
    assert ack is not None and ack.status == "live"
    assert setup.runtime.spawn.call_args.args[0].task["launch_assignment"]["overlays"] == ["frontend"]


@pytest.mark.feature("hosted-overlay-on-hive")
def test_a_member_that_cannot_resolve_an_overlay_fails_the_order_without_launching(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.hive.orders import Ack
    from scripts.targets import _common
    from tests.swarm.overlay_installer import installer

    monkeypatch.setattr(_common, "_install_module", installer(tmp_path, ()))
    setup.store.update("fixture", overlays={"engineer": ["frontend"]})
    assert setup.consumer.apply(setup.order) == Ack("failed", {}, "overlays: overlay frontend not found")
    setup.runtime.spawn.assert_not_called()


def test_spawn_without_validation_is_reported_ambiguous(setup):
    from scripts.hive.orders import Ack

    placed = replace(setup.runtime.spawn.return_value.value, profile_decision={})
    setup.runtime.spawn.return_value = replace(setup.runtime.spawn.return_value, value=placed)
    assert setup.consumer.apply(setup.order) == Ack("failed", {"host_id": "host"}, "ambiguous")


@pytest.mark.parametrize(
    "status,detail,failure",
    [
        ("UNAVAILABLE", "directory does not exist: /x", "unavailable: directory does not exist: /x"),
        ("REFUSED", "", "refused"),
        ("AMBIGUOUS", "init-agent timed out", "ambiguous"),
    ],
)
def test_runtime_failure_carries_its_cause(setup, status, detail, failure):
    from scripts.hive.orders import Ack
    from scripts.swarm_v2.runtime.base import Outcome, Status

    setup.runtime.spawn.return_value = Outcome("spawn", Status[status], "local", detail=detail)
    assert setup.consumer.apply(setup.order) == Ack("failed", {}, failure)


def test_a_serena_router_that_does_not_come_up_fails_the_order_before_spawn(setup, monkeypatch):
    from scripts import serena_router_daemon
    from scripts.hive.orders import Ack

    monkeypatch.setattr(serena_router_daemon, "ensure", lambda: False)
    assert setup.consumer.apply(setup.order) == Ack("failed", {}, "serena")
    setup.runtime.spawn.assert_not_called()


def test_started_order_of_a_dead_pod_fails_restarted_at_once(setup):
    from scripts.hive.orders import Ack, Consumer

    setup.runtime.spawn.side_effect = KeyboardInterrupt
    setup.orders.send("host", setup.order)
    with pytest.raises(KeyboardInterrupt):
        Consumer(setup.redis, "host", setup.runtime, pod="old").poll()
    assert setup.redis.hget(setup.orders.receipt(setup.order), "pod") == "old"
    Consumer(setup.redis, "host", setup.runtime, pod="new").poll()
    assert setup.orders.ack(setup.order) == Ack("failed", {}, "restarted")
    setup.runtime.spawn.assert_called_once()


def test_started_order_of_a_live_pod_keeps_waiting(setup):
    from scripts.hive.orders import Consumer, alive
    from scripts.swarm import lease

    setup.redis.hset(
        setup.orders.receipt(setup.order), mapping={"started": str(lease.now_ms(setup.store)), "pod": "old"}
    )
    alive(setup.redis, "host", "old")
    assert setup.redis.get(setup.orders.pod("host", "old")) == "1"
    assert setup.redis.ttl(setup.orders.pod("host", "old")) == 45
    order = replace(setup.order, expires_at=2**62)
    assert Consumer(setup.redis, "host", setup.runtime, pod="new").apply(order) is None
    setup.runtime.spawn.assert_not_called()


def test_started_order_without_a_recorded_pod_keeps_waiting(setup):
    from scripts.hive.orders import Consumer
    from scripts.swarm import lease

    setup.redis.hset(setup.orders.receipt(setup.order), "started", str(lease.now_ms(setup.store)))
    order = replace(setup.order, expires_at=2**62)
    assert Consumer(setup.redis, "host", setup.runtime, pod="new").apply(order) is None
    setup.runtime.spawn.assert_not_called()


def test_started_order_of_this_pod_keeps_waiting_without_its_liveness_key(setup):
    from scripts.hive.orders import Consumer
    from scripts.swarm import lease

    setup.redis.hset(
        setup.orders.receipt(setup.order), mapping={"started": str(lease.now_ms(setup.store)), "pod": "new"}
    )
    order = replace(setup.order, expires_at=2**62)
    assert Consumer(setup.redis, "host", setup.runtime, pod="new").apply(order) is None
    setup.runtime.spawn.assert_not_called()


def test_the_start_mark_alone_claims_an_order(setup):
    from scripts.hive.orders import Consumer

    setup.redis.hset(setup.orders.receipt(setup.order), "pod", "old")
    assert Consumer(setup.redis, "host", setup.runtime, pod="new").apply(setup.order).status == "live"
    assert setup.redis.hget(setup.orders.receipt(setup.order), "pod") == "old"
    setup.runtime.spawn.assert_called_once()


def test_pod_liveness_key_lives_under_the_hive(setup):
    from scripts.hive import registry

    assert setup.orders.pod("host", "abc") == f"{registry.key('host')}:pod:abc"


def test_launch_names_the_hive_slot_for_a_secret_key_account(setup, monkeypatch):
    from scripts.hive import orders
    from scripts.swarm_v2.runtime.base import Outcome, Status

    slot = "nestor_coltatgmail_com"
    monkeypatch.setattr(
        orders.registry,
        "show",
        lambda client, hive: {
            "slots": [
                {"harness": "codex", "account": "other_account", "kind": "subscription"},
                {"harness": "claude", "account": "nestor-coltatgmail-com", "kind": "subscription"},
                {"harness": "codex", "account": slot, "kind": "subscription"},
            ]
        },
    )
    agent = replace(setup.agent, account="nestor-coltatgmail-com")
    setup.store.execution_registry.update("fixture", agent)
    order = replace(setup.order, slot="nestor-coltatgmail-com")
    placed = replace(setup.runtime.spawn.return_value.value, account=slot)
    setup.runtime.spawn.return_value = Outcome("spawn", Status.OK, "local", placed)
    ack = setup.consumer.launch(order, agent, {"id": order.task})
    assert setup.runtime.spawn.call_args.args[0].task["launch_assignment"]["account"] == slot
    assert ack.status == "live"


@pytest.fixture
def failed_master(setup: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    from scripts import master_claude_login
    from scripts.hive.orders import Consumer, carried
    from scripts.swarm import commands, runtime
    from scripts.swarm.store import AgentRecord
    from scripts.swarm.tick import SpawnError
    from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

    agent = setup.store.start_execution(
        "fixture",
        AgentRecord(
            setup.store.next_name("fixture", "master"),
            "master",
            "master",
            seat="master@fixture",
            state="launching",
            harness="claude",
            profile="master",
            account="account",
            hive="host",
            runtime_target={"host_id": "host"},
        ),
    )
    order = replace(
        setup.order,
        execution_id=agent.execution_id,
        generation=agent.generation,
        profile="master",
        lane="master",
        task="master",
        harness="claude",
    )
    setup.redis.set("prompt", json.dumps(carried("fixture", {"id": "master"}, "master opening")))
    state = SimpleNamespace(open=True, owner=agent.name, refused=False, closed=[])
    pane = "w5M:p3VA"

    def pane_command(argv: list[str]) -> dict[str, Any]:
        if argv == ["agent", "get", pane]:
            if not state.open:
                raise RuntimeError("pane not found")
            return {"name": state.owner}
        assert argv == ["pane", "close", pane]
        assert setup.orders.ack(order) is None
        if state.refused:
            raise RuntimeError("pane close refused")
        state.open = False
        state.closed.append(pane)
        return {}

    herdr = runtime.HerdrRuntime(home=tmp_path, herdr=pane_command)
    monkeypatch.setattr(
        herdr, "spawn", Mock(side_effect=SpawnError("exited before canary", pane_id=pane, harness="claude"))
    )
    monkeypatch.setattr(herdr, "end", Mock(return_value=SimpleNamespace(refusal="", process=0)))
    monkeypatch.setattr(herdr, "live_names", Mock(return_value=set()))
    monkeypatch.setattr(runtime, "_pane_process", Mock(return_value=None))
    monkeypatch.setattr(commands, "hive_id", Mock(return_value="host"))
    monkeypatch.setattr(master_claude_login, "unusable", Mock(return_value=""))
    adapter = LocalHerdrRuntime(herdr)
    consumer = Consumer(setup.redis, "host", adapter)
    return SimpleNamespace(
        setup=setup, agent=agent, order=order, state=state, pane=pane, herdr=herdr, adapter=adapter, consumer=consumer
    )


@pytest.mark.feature("hive-failed-master-launch-pane")
def test_a_failed_master_launch_closes_its_shell_before_acknowledging(failed_master: Any) -> None:
    launch = failed_master
    launch.setup.orders.send("host", launch.order)
    launch.consumer.poll()
    assert launch.state.closed == ["w5M:p3VA"]
    assert launch.state.open is False
    ack = launch.setup.orders.ack(launch.order)
    assert ack.status == "failed"
    assert ack.failure == "refused: exited before canary"
    assert ack.target == {"host_id": "host"}
    assert ack.execution == {"pane_id": "w5M:p3VA"}
    launch.setup.orders.send("host", launch.order)
    launch.consumer.poll()
    assert launch.setup.orders.ack(launch.order) == ack
    assert launch.herdr.spawn.call_count == 1
    assert launch.state.closed == ["w5M:p3VA"]


@pytest.mark.feature("hive-failed-master-launch-pane")
def test_a_failed_master_without_a_pane_keeps_its_failure(failed_master: Any) -> None:
    from scripts.swarm.tick import SpawnError

    launch = failed_master
    launch.herdr.spawn.side_effect = SpawnError("exited before canary", harness="claude")
    launch.setup.orders.send("host", launch.order)
    launch.consumer.poll()
    ack = launch.setup.orders.ack(launch.order)
    assert (ack.status, ack.failure, ack.target, ack.execution) == ("failed", "refused: exited before canary", {}, {})
    assert launch.state.closed == []
    assert launch.herdr.spawn.call_count == 1


@pytest.mark.feature("hive-failed-master-launch-pane")
@pytest.mark.parametrize("blocker", ["foreign", "refused", "raised"])
def test_failed_master_cleanup_retries_after_restart_and_expiry_without_spawning(
    failed_master: Any, monkeypatch: pytest.MonkeyPatch, blocker: str
) -> None:
    from scripts.hive.orders import Consumer
    from scripts.swarm import lease

    launch = failed_master
    terminate = launch.adapter.terminate
    if blocker == "foreign":
        launch.state.owner = "a-successor"
    elif blocker == "refused":
        launch.state.refused = True
    else:
        monkeypatch.setattr(launch.adapter, "terminate", Mock(side_effect=RuntimeError("cleanup unavailable")))
    launch.setup.orders.send("host", launch.order)
    launch.consumer.poll()
    assert launch.setup.orders.ack(launch.order) is None
    assert launch.state.open is True
    assert launch.state.closed == []
    assert launch.herdr.spawn.call_count == 1
    launch.state.owner = launch.agent.name
    launch.state.refused = False
    monkeypatch.setattr(launch.adapter, "terminate", terminate)
    monkeypatch.setattr(lease, "now_ms", Mock(return_value=launch.order.expires_at + 1))
    restarted = Consumer(launch.setup.redis, "host", launch.adapter, pod="replacement-pod")
    restarted.poll()
    assert launch.state.closed == ["w5M:p3VA"]
    ack = launch.setup.orders.ack(launch.order)
    assert (ack.status, ack.failure, ack.target, ack.execution) == (
        "failed",
        "refused: exited before canary",
        {"host_id": "host"},
        {"pane_id": "w5M:p3VA"},
    )
    assert launch.herdr.spawn.call_count == 1


@pytest.mark.feature("hive-command-freshness")
def test_a_reap_rechecks_the_name_after_an_agent_is_adopted(setup: SimpleNamespace) -> None:
    from scripts.hive.orders import Ack, CommandOrder
    from scripts.swarm.store import AgentRecord, SwarmConfig

    name = "master@323133-1638"
    order = CommandOrder(f"reap:{name}", "reap", name=name)
    setup.orders.command("host", order)
    setup.store.create(SwarmConfig("adopted", "agentihooks", 1, 0))
    setup.store.put_agent("adopted", AgentRecord(name, "master", ""))
    assert setup.consumer.poll_commands() == 1
    setup.runtime.herdr.reap_name.assert_not_called()
    assert setup.orders.command_ack("host", order.id) == Ack("failed", {}, "recorded")
    assert not setup.redis.xrange(setup.orders.commands("host"))


@pytest.mark.feature("hive-command-freshness")
@pytest.mark.parametrize("action", ["reap", "retire"])
def test_a_fifteen_minute_old_command_expires_without_touching_the_session(setup: SimpleNamespace, action: str) -> None:
    from scripts.hive.orders import Ack, CommandOrder
    from scripts.swarm import lease

    agent = setup.agent
    order = CommandOrder("late", action, "fixture", agent.name, agent.execution_id, agent.generation)
    if action == "reap":
        order = CommandOrder("late", "reap", name="unrecorded")
    sent = lease.now_ms(setup.store) - 900_000
    setup.redis.xadd(setup.orders.commands("host"), {"order": order.encode()}, id=f"{sent}-17")
    assert setup.consumer.poll_commands() == 1
    setup.runtime.herdr.reap_name.assert_not_called()
    setup.runtime.terminate.assert_not_called()
    receipt = setup.orders.launch_receipt("host", "fixture", agent.execution_id, agent.generation)
    assert not setup.redis.hexists(receipt, "retired")
    assert setup.orders.command_ack("host", order.id) == Ack("failed", {}, "expired")


@pytest.mark.feature("hive-command-freshness")
@pytest.mark.parametrize("state", [None, "ended", "finished"])
def test_a_fresh_stray_or_ended_generation_can_still_be_reaped(setup: SimpleNamespace, state: str | None) -> None:
    from scripts.hive.orders import Ack, CommandOrder
    from scripts.swarm.store import AgentRecord

    name = "engineer@323133-0007"
    if state:
        setup.store.put_agent("fixture", AgentRecord(name, "eng", "old", state=state))
    order = CommandOrder(f"reap:{name}", "reap", name=name)
    setup.orders.command("host", order)
    setup.runtime.herdr.reap_name.return_value = True
    assert setup.consumer.poll_commands() == 1
    setup.runtime.herdr.reap_name.assert_called_once_with(name)
    assert setup.orders.command_ack("host", order.id) == Ack("done", {})


@pytest.mark.feature("hive-command-freshness")
@pytest.mark.parametrize("age,expected", [(90_000, "done"), (90_001, "failed")])
def test_command_age_uses_the_stream_clock_at_execution(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, age: int, expected: str
) -> None:
    from scripts.hive import registry
    from scripts.hive.orders import COMMAND_LIVE_MS, CommandOrder
    from scripts.swarm import lease

    assert COMMAND_LIVE_MS == registry.LIVE_MS == 90_000
    order = CommandOrder("edge", "reap", name="gone")
    setup.redis.xadd(setup.orders.commands("host"), {"order": order.encode()}, id="1000000-1")
    server = 1_000_000 + age
    monkeypatch.setattr(setup.redis, "time", lambda: (server // 1000, (server % 1000) * 1000 + 999))
    monkeypatch.setattr(lease, "now_ms", lambda store: server + (900_000 if expected == "done" else -900_000))
    setup.runtime.herdr.reap_name.return_value = True
    assert setup.consumer.poll_commands() == 1
    assert setup.orders.command_ack("host", order.id).status == expected
    assert setup.runtime.herdr.reap_name.called is (expected == "done")


@pytest.mark.feature("hive-command-freshness")
@pytest.mark.parametrize("reason", ["recorded", "expired"])
def test_a_refused_reap_allows_a_fresh_judgement_with_the_same_id(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    from scripts.hive.orders import Ack, CommandOrder
    from scripts.hive.reports import Reports
    from scripts.swarm.runtime import HerdrRuntime

    runtime = HerdrRuntime()
    monkeypatch.setattr(runtime, "hive", Reports(setup.redis))
    order = CommandOrder("again", "reap", name="stray")
    receipt = setup.orders.command_receipt("host", order.id)
    setup.redis.hset(receipt, mapping={"sent": "1", "ack": Ack("failed", {}, reason).encode()})
    assert not runtime._order("host", order, order.name)
    assert reason in runtime.refusals[order.name]["refusal"]
    assert not setup.redis.exists(receipt)
    assert not runtime._order("host", order, order.name)
    setup.runtime.herdr.reap_name.return_value = True
    assert setup.consumer.poll_commands() == 1
    assert runtime._order("host", order, order.name)
    setup.runtime.herdr.reap_name.assert_called_once_with(order.name)


@pytest.mark.feature("hive-command-freshness")
def test_a_retire_cannot_follow_a_reopened_session_or_another_name(setup: SimpleNamespace) -> None:
    from scripts.hive.orders import Ack, CommandOrder
    from scripts.swarm import lease

    agent = setup.agent
    order = CommandOrder("retire", "retire", "fixture", agent.name, agent.execution_id, agent.generation)
    assert setup.consumer.command(replace(order, name="another")) == Ack("failed", {}, "identity")
    now = lease.now_ms(setup.store)
    setup.redis.xadd(setup.orders.commands("host"), {"order": order.encode()}, id=f"{now - 1000}-0")
    setup.store.put_agent("fixture", replace(agent, launched_at=now))
    assert setup.consumer.poll_commands() == 1
    setup.runtime.terminate.assert_not_called()
    assert setup.orders.command_ack("host", order.id) == Ack("failed", {}, "recorded")


@pytest.mark.feature("agent-record-older-copy-never-wins")
def test_a_resume_on_a_hive_whose_clock_runs_behind_still_replaces_the_launch(setup: SimpleNamespace) -> None:
    from scripts.hive.orders import DONE, CommandOrder

    copy = replace(setup.agent, state="working", pane_id="old", launched_at=9_000)
    setup.store.put_agent("fixture", copy)
    assert setup.store.claim("fixture", "task", copy.name, 600_000)
    placed = replace(setup.runtime.spawn.return_value.value, pane_id="new", launched_at=1_234)
    setup.runtime.recover.return_value = replace(setup.runtime.spawn.return_value, value=placed)
    order = CommandOrder(
        "resume:1", "resume", "fixture", copy.name, copy.execution_id, copy.generation, "back", 9_000, "old"
    )

    assert setup.consumer.resume(order).status == DONE

    setup.store.put_agent("fixture", copy)
    for held in (setup.store.agents("fixture")[0], setup.store.execution("fixture", copy.execution_id)):
        assert (held.pane_id, held.launched_at) == ("new", 9_001)


@pytest.mark.feature("hive-command-freshness")
@pytest.mark.parametrize("reason", ["recorded", "expired"])
def test_launch_cleanup_consumes_refusal_before_a_later_reap(setup: SimpleNamespace, reason: str) -> None:
    from scripts.hive.launch import HiveLaunch
    from scripts.hive.orders import Ack

    launch = HiveLaunch(setup.store, "fixture", setup.held, Mock())
    receipt = setup.orders.command_receipt("host", f"reap:{setup.agent.name}:{setup.order.execution_id}")
    setup.redis.hset(receipt, mapping={"sent": "1", "ack": Ack("failed", {}, reason).encode()})
    launch.reap(setup.order, setup.agent)
    assert not setup.redis.exists(receipt)
    assert not setup.redis.xrange(setup.orders.commands("host"))
    launch.reap(setup.order, setup.agent)
    assert len(setup.redis.xrange(setup.orders.commands("host"))) == 1


@pytest.mark.feature("hive-command-freshness")
def test_a_multi_execution_reap_checks_all_generations_before_touching_any_target(setup: SimpleNamespace) -> None:
    from scripts.hive.orders import FOREIGN, RECORDED, CommandOrder

    old = setup.agent
    setup.store.put_agent("fixture", replace(old, state="ended"))
    active = setup.store.start_execution("fixture", replace(old, execution_id="", generation=0), old.execution_id)
    prefix = f"reap:{old.name}:{old.execution_id}:{old.generation},"
    order = CommandOrder(f"{prefix}{active.execution_id}:{active.generation}", "reap", name=old.name)
    assert setup.consumer.command(order) == RECORDED
    assert setup.consumer.command(replace(order, id=f"{prefix}{active.execution_id}:999")) == FOREIGN
    assert setup.consumer.command(replace(order, id=f"{prefix}unknown:1")) == FOREIGN
    setup.runtime.terminate.assert_not_called()
    setup.runtime.herdr.reap_name.assert_not_called()
    for agent in (old, active):
        receipt = setup.orders.launch_receipt("host", "fixture", agent.execution_id, agent.generation)
        assert not setup.redis.hexists(receipt, "retired")
