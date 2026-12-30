import argparse
import json
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import terminate_agent
from scripts.storage.errors import StoreError
from scripts.swarm import (
    capacity,
    cli,
    host_budget,
    incidents,
    lease,
    local_slots,
    metrics,
    metrics_outbox,
    metrics_swarm,
    quota_view,
)
from scripts.swarm.host_budget import UNKNOWN, Room
from scripts.swarm.probe import ROOT
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_v2 import deployed
from tests.swarm.test_capacity import _store, account
from tests.swarm.test_tick import FakeLedger
from tests.test_swarm_v2_deployed_runtime import Pods, PoolPods, _policy, _worker_pod, _workers

pytestmark = pytest.mark.unit

REAL_HOST = HerdrRuntime.host

DEPLOYED = {"AGENTIHOOKS_DEPLOYMENT": "distributed"}
NODE_OFF = (
    "host room off: a deployed controller's own node says nothing about worker capacity and no worker pool "
    "reading is wired, so spawns pass"
)
PRESSURE_OFF = (
    "host pressure alert off: a deployed controller's own node says nothing about worker capacity; "
    "the host room line shows the worker pool reading or why it is off"
)
WORKERS_OFF = (
    "host room off: the Kubernetes runtime is not configured on this deployed controller, "
    "so the worker pool cannot be read and spawns pass"
)


@pytest.fixture
def no_node(monkeypatch):
    def own_node(*args, **kwargs):
        raise AssertionError("the deployed controller read its own node")

    monkeypatch.setattr(host_budget, "read_host", own_node)


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, False),
        ({"AGENTIHOOKS_DEPLOYMENT": "local"}, False),
        (DEPLOYED, True),
        ({"AGENTIHOOKS_DEPLOYMENT": "compose"}, True),
    ],
)
def test_deployed_mode_is_any_deployment_other_than_local(environ, expected):
    assert host_budget.deployed(environ) is expected


def test_the_deployed_controller_host_room_is_off_without_reading_its_own_node(no_node, monkeypatch):
    monkeypatch.setattr(HerdrRuntime, "host", REAL_HOST)
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    assert HerdrRuntime().host() == Room(None, NODE_OFF, UNKNOWN)


def test_a_local_controller_host_room_still_reads_its_own_node(monkeypatch):
    sample = host_budget.HostSample(load1=0.5, cpus=8, available_mb=64000, agents=2)
    monkeypatch.setattr(host_budget, "read_host", lambda: sample)
    monkeypatch.setattr(HerdrRuntime, "host", REAL_HOST)
    monkeypatch.delenv("AGENTIHOOKS_DEPLOYMENT", raising=False)
    assert HerdrRuntime().host() is sample


def test_status_shows_the_deployed_host_room_off_reason_from_the_capacity_decision(no_node, monkeypatch):
    from scripts.swarm import quota_view

    monkeypatch.setattr(HerdrRuntime, "host", REAL_HOST)
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setattr(capacity, "accounts", lambda env, now, refresh=True: [])
    config = SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0)
    decision = HerdrRuntime().quota_capacity(config, [], 100, {"eng": 1, "ci": 0, "plan": 0})
    assert quota_view.host_line(decision["host"]) == f"host room unknown: {NODE_OFF}"


def test_deployed_host_pressure_reads_no_node_and_status_names_the_off_reason(no_node):
    store = _store()
    assert incidents.host_pressure(store, "sw", DEPLOYED) == []
    assert incidents.status_lines(store, "sw") == [PRESSURE_OFF]


def test_local_host_pressure_clears_the_off_reason(monkeypatch):
    store = _store()
    incidents.host_pressure(store, "sw", DEPLOYED)
    monkeypatch.setattr(host_budget, "read_host", lambda: None)
    assert incidents.host_pressure(store, "sw", {}) == []
    assert incidents.status_lines(store, "sw") == []


def test_status_prints_the_host_pressure_off_reason(no_node, monkeypatch, capsys):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    monkeypatch.setattr(cli, "LedgerClient", lambda: FakeLedger([]))
    incidents.host_pressure(store, "sw", DEPLOYED)
    cli.cmd_status(store, SimpleNamespace(slug="sw", json=False))
    assert PRESSURE_OFF in capsys.readouterr().out.splitlines()


def test_deployed_live_inputs_read_the_worker_pool_host(no_node, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    monkeypatch.setattr(capacity, "accounts", lambda env, now, refresh=True: [])
    pool, seen = object(), []
    monkeypatch.setattr(
        deployed, "worker_host", lambda environ, slug, store: seen.append((environ, slug, store)) or pool
    )
    inputs = capacity.live_inputs("sw", store, FakeLedger([]), DEPLOYED, 5_000)
    assert inputs.host is pool
    assert seen == [(DEPLOYED, "sw", store)]


def test_worker_host_is_off_with_its_reason_without_the_kubernetes_runtime(no_node):
    assert deployed.worker_host(DEPLOYED, "sw")() == Room(None, WORKERS_OFF, UNKNOWN)


def test_worker_host_is_off_with_the_refusal_when_the_runtime_settings_are_refused(no_node):
    environ = {**DEPLOYED, deployed.API_URL_ENV: "http://control"}
    assert deployed.worker_host(environ, "sw")() == Room(
        None,
        f"{WORKERS_OFF}: the Kubernetes runtime needs {', '.join(deployed.REQUIRED)}",
        UNKNOWN,
    )


def test_worker_host_reads_the_worker_namespace_pods(no_node, tmp_path, monkeypatch):
    pods = PoolPods("swarm-pod-proof", [_worker_pod("Running")])
    apis, slugs = [], []
    monkeypatch.setattr(deployed, "pod_api", lambda environ, namespace: apis.append((environ, namespace)) or pods)
    real = deployed.Workers.from_environ
    monkeypatch.setattr(
        deployed.Workers, "from_environ", lambda environ, slug: slugs.append(slug) or real(environ, slug)
    )
    policy = tmp_path / "pool-policy.json"
    pool = {"pods": 4, "cpu_millis": 8000, "memory_mib": 12288}
    policy.write_text(json.dumps({**json.loads(_policy(tmp_path).read_text()), "worker_pool": pool}))
    environ = {**DEPLOYED, **_workers(tmp_path, **{deployed.POLICY_ENV: str(policy)})}
    room = deployed.worker_host(environ, "sw")()
    assert apis == [(environ, json.loads(policy.read_text())["namespace"])]
    assert slugs == ["sw"]
    assert pods.selectors == [""]
    assert (room.room, room.limit) == (2, "memory")


def _hive(id_, room, excluded=(), draining="no", version="9.9.9"):
    return {"id": id_, "room": room, "excluded": list(excluded), "draining": draining, "version": version}


def _hold(store, slug, machine, count):
    now = lease.now_ms(store)
    for i in range(count):
        store.redis.hset(local_slots.key(machine), f"{slug}/held-{i}", now)


class _UnreadPods(Pods):
    def list_quotas(self):
        raise AssertionError("read the worker pool quotas")

    def list_pods(self, selector):
        raise AssertionError("read the worker pool pods")


def _pool_environ(tmp_path, **changes):
    policy = tmp_path / "pool-policy.json"
    pool = {"pods": 4, "cpu_millis": 8000, "memory_mib": 12288}
    policy.write_text(json.dumps({**json.loads(_policy(tmp_path).read_text()), "worker_pool": pool}))
    return {**DEPLOYED, **_workers(tmp_path, **{deployed.POLICY_ENV: str(policy), **changes})}


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_sums_admission_room_over_hives_taking_a_scaled_lane(no_node, tmp_path, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    monkeypatch.setattr(deployed, "pod_api", lambda environ, namespace: _UnreadPods("swarm-pod-proof"))
    monkeypatch.setattr(deployed, "readable_hives", lambda s: ([_hive("hive-a", 4), _hive("hive-b", 3)], {}))
    room = deployed.worker_host(_pool_environ(tmp_path), "sw", store)()
    assert (room.room, room.limit) == (7, "hive admission")


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_excludes_a_masters_only_hive_and_a_draining_hive(no_node, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    hives = [
        _hive("hive-a", 4),
        _hive("hive-b", 3),
        _hive("hive-masters", 9, excluded=["eng", "ci", "plan", "engineer", "cicd", "planner"]),
        _hive("hive-draining", 9, draining="yes"),
    ]
    monkeypatch.setattr(deployed, "readable_hives", lambda s: (hives, {}))
    room = deployed.worker_host(DEPLOYED, "sw", store)()
    assert room.room == 7


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_is_zero_when_no_live_hive_takes_a_scaled_lane(no_node, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    hives = [
        _hive("hive-masters", 9, excluded=["eng", "ci", "plan", "engineer", "cicd", "planner"]),
        _hive("hive-draining", 9, draining="yes"),
    ]
    monkeypatch.setattr(deployed, "readable_hives", lambda s: (hives, {}))
    room = deployed.worker_host(DEPLOYED, "sw", store)()
    assert (room.room, room.limit) == (0, "hive admission")


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_a_hive_that_excludes_the_lanes_or_only_their_profiles_gives_no_deployed_host_room(
    no_node: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    hives = [
        _hive("hive-lanes", 4, excluded=["eng", "ci", "plan"]),
        _hive("hive-profiles", 3, excluded=["engineer", "cicd", "planner"]),
    ]
    monkeypatch.setattr(deployed, "readable_hives", lambda _store: (hives, {}))
    room = deployed.worker_host(DEPLOYED, "sw", store)()
    assert room == Room(0, "hive admission room: no live hive takes eng, ci or plan", "hive admission")


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_the_deployed_host_room_names_each_hive_it_read_from_the_swarms_store(
    no_node: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    read: list[RedisStore] = []

    def readable(asked: RedisStore) -> tuple[list[dict[str, Any]], dict[str, str]]:
        read.append(asked)
        return [_hive("hive-a", 4), _hive("hive-b", 3)], {}

    monkeypatch.setattr(deployed, "readable_hives", readable)
    room = deployed.worker_host(DEPLOYED, "sw", store)()
    assert room == Room(7, "hive admission room across hive-a, hive-b", "hive admission")
    assert read == [store]


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_falls_back_to_the_worker_pool_on_a_hive_read_failure(no_node, tmp_path, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))

    def boom(s):
        raise StoreError("hive registry unreachable")

    monkeypatch.setattr(deployed, "readable_hives", boom)
    pods = PoolPods("swarm-pod-proof", [_worker_pod("Running")])
    monkeypatch.setattr(deployed, "pod_api", lambda environ, namespace: pods)
    room = deployed.worker_host(_pool_environ(tmp_path), "sw", store)()
    assert room.room == 2
    assert "hive admission unreadable (StoreError: hive registry unreachable)" in room.reason
    assert room.reason.endswith("memory")


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_falls_back_to_the_worker_pool_on_malformed_hive_data(no_node, tmp_path, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))

    def boom(s):
        raise KeyError("measured_at")

    monkeypatch.setattr(deployed, "readable_hives", boom)
    pods = PoolPods("swarm-pod-proof", [_worker_pod("Running")])
    monkeypatch.setattr(deployed, "pod_api", lambda environ, namespace: pods)
    room = deployed.worker_host(_pool_environ(tmp_path), "sw", store)()
    assert room.room == 2
    assert "hive admission unreadable (KeyError: 'measured_at')" in room.reason


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_hive_placement_does_not_change_which_host_room_a_deployed_swarm_reads(no_node, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    monkeypatch.setattr(deployed, "readable_hives", lambda s: ([_hive("hive-a", 4), _hive("hive-b", 3)], {}))
    off = deployed.worker_host(DEPLOYED, "sw", store)()
    store.update("sw", hive_placement=True)
    on = deployed.worker_host(DEPLOYED, "sw", store)()
    assert (off.room, off.limit) == (7, "hive admission")
    assert (on.room, on.limit) == (7, "hive admission")


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_a_kubernetes_proof_swarm_still_reads_the_worker_pool(no_node, tmp_path, monkeypatch):
    store = _store()
    slug = "proof-abc123-task-1"
    store.create(SwarmConfig(slug, "/repo", max_eng=1, max_ci=0, max_plan=0))
    called = []
    monkeypatch.setattr(deployed, "readable_hives", lambda s: called.append(True) or ([_hive("hive-a", 4)], {}))
    pods = PoolPods("swarm-pod-proof", [_worker_pod("Running")])
    monkeypatch.setattr(deployed, "pod_api", lambda environ, namespace: pods)
    environ = {**_pool_environ(tmp_path), deployed.KUBERNETES_PROOF_ENV: slug}
    room = deployed.worker_host(environ, slug, store)()
    assert (room.room, room.limit) == (2, "memory")
    assert called == []


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_a_proof_named_swarm_not_pinned_by_the_env_still_reads_hive_room(no_node, monkeypatch):
    store = _store()
    slug = "proof-abc123-task-1"
    store.create(SwarmConfig(slug, "/repo", max_eng=1, max_ci=0, max_plan=0))
    monkeypatch.setattr(deployed, "readable_hives", lambda s: ([_hive("hive-a", 4)], {}))
    room = deployed.worker_host(DEPLOYED, slug, store)()
    assert (room.room, room.limit) == (4, "hive admission")


def _zero_pool_environ(tmp_path, **changes):
    policy = tmp_path / "pool-policy.json"
    pool = {"pods": 1, "cpu_millis": 1, "memory_mib": 1}
    policy.write_text(json.dumps({**json.loads(_policy(tmp_path).read_text()), "worker_pool": pool}))
    return {**DEPLOYED, **_workers(tmp_path, **{deployed.POLICY_ENV: str(policy), **changes})}


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_capacity_autoscaled_counts_hive_room_not_the_zero_worker_pool_for_a_deployed_swarm(
    no_node, tmp_path, monkeypatch
):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    monkeypatch.setattr(capacity, "accounts", lambda env, now, refresh=True: [account("a", cap=10)])
    hives = [
        _hive("hive-a", 4),
        _hive("hive-b", 3),
        _hive("hive-masters", 5, excluded=["eng", "ci", "plan", "engineer", "cicd", "planner"]),
    ]
    monkeypatch.setattr(deployed, "readable_hives", lambda s: (hives, {}))
    pods = PoolPods("swarm-pod-proof", [])
    monkeypatch.setattr(deployed, "pod_api", lambda environ, namespace: pods)
    environ = _zero_pool_environ(tmp_path)
    assert deployed.worker_host(environ, "sw", None)().room == 0
    config = store.config("sw")
    assert config.engine == "events"
    assert config.hive_placement is False
    inputs = capacity.live_inputs("sw", store, FakeLedger([]), environ, 0)
    _, decision = capacity.autoscaled(config, inputs)
    assert decision is not None
    assert decision["host"]["room"] == 7
    assert decision["pending_raise"]["target"] == 7
    assert "ceiling 0 of 7" in decision["reason"]


class _QuotaPods(Pods):
    def __init__(self, namespace, quotas):
        super().__init__(namespace)
        self.quotas = quotas

    def list_quotas(self):
        return self.quotas

    def list_pods(self, selector):
        return []


QUOTA_EXHAUSTED = [
    {
        "status": {
            "hard": {"pods": "5", "cpu": "18000m", "memory": "34816Mi"},
            "used": {"pods": "5", "cpu": "0", "memory": "0Mi"},
        }
    }
]


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_counts_hive_room_over_a_quota_exhausted_worker_pool(no_node, tmp_path, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    monkeypatch.setattr(deployed, "pod_api", lambda environ, namespace: _QuotaPods("swarm-pod-proof", QUOTA_EXHAUSTED))
    monkeypatch.setattr(deployed, "readable_hives", lambda s: ([_hive("hive-a", 4)], {}))
    room = deployed.worker_host(_pool_environ(tmp_path), "sw", store)()
    assert (room.room, room.limit) == (4, "hive admission")


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_reads_the_quota_exhausted_worker_pool_without_any_hive(no_node, tmp_path, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    monkeypatch.setattr(deployed, "pod_api", lambda environ, namespace: _QuotaPods("swarm-pod-proof", QUOTA_EXHAUSTED))
    monkeypatch.setattr(deployed, "readable_hives", lambda s: ([], {}))
    room = deployed.worker_host(_pool_environ(tmp_path), "sw", store)()
    assert room.room == 0
    assert "worker namespace quota leaves 0 Pods, 18000m CPU and 34816 MiB memory" in room.reason


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_bounds_the_root_hive_by_its_local_slot_limit(no_node, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0, local_max_agents=20))
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    _hold(store, "sw", ROOT, 8)
    monkeypatch.setattr(deployed, "readable_hives", lambda s: ([_hive(ROOT, 10), _hive("hive-b", 3)], {}))
    room = deployed.worker_host(DEPLOYED, "sw", store)()
    assert (room.room, room.limit) == (13, "hive admission")


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_bounds_the_root_hive_by_held_slots_tighter_than_its_room(no_node, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0, local_max_agents=12))
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    _hold(store, "sw", ROOT, 8)
    monkeypatch.setattr(deployed, "readable_hives", lambda s: ([_hive(ROOT, 10)], {}))
    room = deployed.worker_host(DEPLOYED, "sw", store)()
    assert (room.room, room.limit) == (4, "hive admission")


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_is_zero_when_every_live_hive_is_unreadable(no_node, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    monkeypatch.setattr(deployed, "readable_hives", lambda s: ([], {"hive-a": "No permissions to access a key"}))
    room = deployed.worker_host(DEPLOYED, "sw", store)()
    assert room.room == 0
    assert "hive-a" in room.reason
    assert "No permissions to access a key" in room.reason


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_names_a_partly_unreadable_hive_while_summing_the_rest(no_node, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    monkeypatch.setattr(
        deployed,
        "readable_hives",
        lambda s: ([_hive("hive-a", 4)], {"hive-b": "No permissions to access a key"}),
    )
    room = deployed.worker_host(DEPLOYED, "sw", store)()
    assert room.room == 4
    assert "hive-b" in room.reason
    assert "No permissions to access a key" in room.reason


@pytest.mark.feature("swarm-deployed-autoscale-hive-room")
def test_deployed_host_room_falls_back_to_the_worker_pool_with_an_empty_hive_list(no_node, tmp_path, monkeypatch):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    monkeypatch.setattr(deployed, "readable_hives", lambda s: ([], {}))
    pods = PoolPods("swarm-pod-proof", [_worker_pod("Running")])
    monkeypatch.setattr(deployed, "pod_api", lambda environ, namespace: pods)
    room = deployed.worker_host(_pool_environ(tmp_path), "sw", store)()
    assert (room.room, room.limit) == (2, "memory")


def test_worker_pools_are_unread_without_the_kubernetes_runtime_or_with_refused_settings():
    assert deployed.worker_pools(DEPLOYED, "sw") is None
    assert deployed.worker_pools({**DEPLOYED, deployed.API_URL_ENV: "http://control"}, "sw") is None


def test_worker_pools_read_the_declared_worker_pool_in_the_worker_namespace(tmp_path, monkeypatch):
    placed = {**_worker_pod("Running"), "spec": {**_worker_pod("Running")["spec"], "nodeName": "n1"}}
    pods = PoolPods("swarm-pod-proof", [placed])
    apis, slugs = [], []
    monkeypatch.setattr(deployed, "pod_api", lambda environ, namespace: apis.append((environ, namespace)) or pods)
    real = deployed.Workers.from_environ
    monkeypatch.setattr(
        deployed.Workers, "from_environ", lambda environ, slug: slugs.append(slug) or real(environ, slug)
    )
    policy = tmp_path / "pool-policy.json"
    declared = json.loads(_policy(tmp_path).read_text())
    environ = {**DEPLOYED, **_workers(tmp_path, **{deployed.POLICY_ENV: str(policy)})}
    policy.write_text(json.dumps(declared))
    assert deployed.worker_pools(environ, "sw") is None
    policy.write_text(json.dumps({**declared, "worker_pool": {"pods": 4, "cpu_millis": 8000, "memory_mib": 12288}}))
    assert deployed.worker_pools(environ, "sw")() == [
        {"pool": declared["namespace"], "configured_maximum": 4, "nodes": 1}
    ]
    assert slugs == ["sw", "sw"]
    assert apis == [(environ, declared["namespace"])]


def test_the_autoscale_command_on_a_deployed_controller_names_the_off_reason(no_node, monkeypatch, capsys):
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    for name, value in DEPLOYED.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(deployed.API_URL_ENV, raising=False)
    monkeypatch.setattr(capacity, "accounts", lambda env, now, refresh=True: [])
    monkeypatch.setattr(cli, "LedgerClient", lambda: FakeLedger([]))
    cli.cmd_autoscale(store, argparse.Namespace(slug="sw", fixture=None, json=False))
    assert f"host room None: {WORKERS_OFF}" in capsys.readouterr().out.splitlines()


def test_the_autoscale_preview_reads_the_host_room_the_tick_granted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def local_host(*args: object, **kwargs: object) -> None:
        raise AssertionError("the preview read the local host")

    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    host = {"room": 6, "reason": "worker quota leaves 6 Pods", "limit": "quota pods", "held": False, "granted_at": 1}
    store.redis.set(store.key("sw", "quota-capacity"), json.dumps({"host": host}))
    monkeypatch.setattr(host_budget, "read_host", local_host)
    monkeypatch.setattr(capacity, "accounts", lambda env, now, refresh=True: [])
    monkeypatch.setattr(cli, "LedgerClient", lambda: FakeLedger([]))
    cli.cmd_autoscale(store, argparse.Namespace(slug="sw", fixture=None, json=False))
    assert "host room 6: worker quota leaves 6 Pods" in capsys.readouterr().out.splitlines()


@pytest.fixture
def metrics_spool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def shipped(*args: object) -> bool:
        return True

    def ledger_rows(*args: object) -> None:
        return None

    monkeypatch.setattr(metrics_outbox, "spool_path", lambda: tmp_path / "metrics-outbox.sqlite")
    monkeypatch.setattr(metrics_outbox, "post", shipped)
    monkeypatch.setattr(metrics.metrics_ledger, "record", ledger_rows)
    monkeypatch.delenv("AGENTIHOOKS_DEPLOYMENT", raising=False)


def _metrics_host_row(store: RedisStore) -> dict[str, Any]:
    sink = {"AGENTIHOOKS_METRICS_URL": "http://ch:8123", "AGENTIHOOKS_METRICS_USER": "writer"}
    swarm = metrics_swarm.TickInput(store, {"tasks": []}, [], lambda url: None, None)
    assert metrics.record_pass("sw", 1_800_000_000_000, 0, {**os.environ, **sink}, swarm) == []
    rows = metrics_outbox.read_recent("host_samples", 1_800_000_000_000)
    assert rows is not None and len(rows) == 1
    return rows[0]


def _metrics_store() -> RedisStore:
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    return store


def _decide(store: RedisStore, monkeypatch: pytest.MonkeyPatch, host: Callable[[], object]) -> dict[str, Any]:
    def no_accounts(environ: object, now: float, refresh: bool = True) -> list[capacity.Account]:
        return []

    monkeypatch.setattr(capacity, "accounts", no_accounts)
    runtime = HerdrRuntime()
    monkeypatch.setattr(runtime, "host", host)
    decision = runtime.quota_capacity(store.config("sw"), [], 100, {"eng": 1, "ci": 0, "plan": 0})
    store.redis.set(store.key("sw", "quota-capacity"), json.dumps(decision))
    return decision["host"]


@pytest.mark.feature("metrics-host-row-deployed-room")
@pytest.mark.parametrize(("hives", "room", "known"), [([("hive-a", 4), ("hive-b", 3)], 7, 1), ([], -1, 0)])
def test_the_deployed_metrics_host_row_reports_the_room_of_the_host_room_line(
    no_node: None,
    metrics_spool: None,
    monkeypatch: pytest.MonkeyPatch,
    hives: list[tuple[str, int]],
    room: int,
    known: int,
) -> None:
    def readable(store: RedisStore) -> tuple[list[dict[str, Any]], dict[str, str]]:
        return [_hive(*hive) for hive in hives], {}

    store = _metrics_store()
    monkeypatch.setattr(deployed, "readable_hives", readable)
    host = _decide(store, monkeypatch, deployed.worker_host(DEPLOYED, "sw", store))
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    row = _metrics_host_row(store)
    shown = row["room"] if row["room_known"] else "unknown"
    assert f"host room {shown}: {row['room_reason']}" == quota_view.host_line(host)
    assert (row["room"], row["room_known"]) == (room, known)
    machine = ("available_mb", "load_per_cpu", "live_agents", "swap_used_mb", "swap_total_mb", "agent_mb")
    assert [row[key] for key in machine] == [0, 0.0, 0, 0, 0, 0]


@pytest.mark.feature("metrics-host-row-deployed-room")
def test_the_deployed_metrics_host_row_names_the_off_reason_before_any_decision(
    no_node: None, metrics_spool: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    row = _metrics_host_row(_metrics_store())
    assert (row["room"], row["room_known"], row["room_reason"]) == (-1, 0, NODE_OFF)


@pytest.mark.feature("metrics-host-row-deployed-room")
@pytest.mark.parametrize("sample", [host_budget.HostSample(load1=4.0, cpus=8, available_mb=7_000, agents=0), None])
def test_the_local_metrics_host_row_sizes_its_own_reading_before_any_decision(
    metrics_spool: None, monkeypatch: pytest.MonkeyPatch, sample: host_budget.HostSample | None
) -> None:
    monkeypatch.setattr(host_budget, "read_host", lambda: sample)
    store = _metrics_store()
    expected = host_budget.spawn_room(store.config("sw"), sample, None)
    row = _metrics_host_row(store)
    assert row["room_reason"] == expected.reason
    assert (row["room"], row["room_known"]) == ((-1, 0) if expected.room is None else (expected.room, 1))


@pytest.mark.feature("metrics-host-row-deployed-room")
def test_the_local_metrics_host_row_samples_its_node_and_carries_the_granted_room(
    metrics_spool: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = host_budget.HostSample(load1=4.0, cpus=8, available_mb=7_000, agents=0)
    monkeypatch.setattr(host_budget, "read_host", lambda: sample)
    store = _metrics_store()
    host = _decide(store, monkeypatch, lambda: sample)
    row = _metrics_host_row(store)
    assert (row["available_mb"], row["load_per_cpu"]) == (7_000, 0.5)
    assert (row["room"], row["room_known"], row["room_reason"]) == (10, 1, host["reason"])


@pytest.mark.feature("metrics-host-row-deployed-room")
def test_an_unreadable_local_node_still_writes_the_metrics_host_row(
    metrics_spool: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_budget, "read_host", lambda: None)
    row = _metrics_host_row(_metrics_store())
    assert (row["available_mb"], row["load_per_cpu"], row["room_known"]) == (0, 0.0, 0)
