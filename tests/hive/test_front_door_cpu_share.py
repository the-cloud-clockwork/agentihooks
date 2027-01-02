import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import headroom
from scripts.hive.launch import Selection
from scripts.swarm import lease
from scripts.swarm_v2.runtime.base import SpawnRequest
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_controller_launch import write_hive
from tests.hive.test_master_fallback_launch import signed_in


def busy_hive(setup: SimpleNamespace, **changes: Any) -> None:
    reading = {
        "cpus": 16,
        "load5": 14.3,
        "used_cpus": 9.76,
        "used_cpus5": 9.76,
        "available_mb": 60 * 1024,
        "total_mb": 64 * 1024,
        "measured_at": lease.now_ms(setup.store),
        **changes,
    }
    setup.store.redis.set(headroom.key("remote"), json.dumps(reading))


def launch_request(setup: SimpleNamespace, lane: str, seat: str) -> tuple[SpawnRequest, Selection]:
    task = {**signed_in(setup), "seat": seat, "controller_epoch": setup.held.epoch}
    selected = setup.launcher.select(setup.config, "master", task)
    assert isinstance(selected, Selection)
    name = setup.store.next_name(setup.config.slug, lane)
    return SpawnRequest(setup.config, lane, name, task), selected


@pytest.mark.feature("front-door-cpu-share")
@pytest.mark.parametrize("seat", ["master@fixture", ""])
def test_front_door_starts_on_its_only_eligible_hive_above_worker_cpu_share(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, seat: str
) -> None:
    request, _ = launch_request(setup, "master", seat)
    busy_hive(setup)
    selected = setup.launcher._admitted_selection(request)
    assert isinstance(selected, Selection), selected
    if seat:
        sent = []
        monkeypatch.setattr(setup.launcher, "wait", sent.append)
        setup.launcher.start(request, selected, request.task)
        assert len(sent) == 1
        assert sent[0].hive == "remote"
        assert sent[0].lane == "master"


@pytest.mark.feature("front-door-cpu-share")
@pytest.mark.parametrize("lane,seat", [("eng", ""), ("expert", ""), ("master", "master-2@fixture")])
def test_worker_expert_and_backend_master_keep_the_cpu_share_refusal(
    setup: SimpleNamespace, lane: str, seat: str
) -> None:
    request, selected = launch_request(setup, lane, seat)
    busy_hive(setup)
    refused = setup.launcher.reserve_room(request, selected)
    assert "cpu" in refused
    assert "40 percent swarm share" in refused


@pytest.mark.feature("front-door-cpu-share")
@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"available_mb": 100}, "ram"),
        ({"pod_available_mb": 100, "pod_total_mb": 64 * 1024}, "ram"),
        ({"load5": 16.0, "used_cpus": 16.0, "used_cpus5": 16.0}, "cpu"),
        ({"pod_cpus": 1, "pod_load": 1.0}, "cpu"),
        ({"disk_free_gb": 1, "disk_floor_gb": 50}, "disk"),
    ],
)
def test_front_door_retains_physical_resource_refusals(
    setup: SimpleNamespace, changes: dict[str, Any], reason: str
) -> None:
    request, selected = launch_request(setup, "master", "master@fixture")
    busy_hive(setup, load5=0.0, used_cpus=0.0, used_cpus5=0.0)
    reading = json.loads(setup.store.redis.get(headroom.key("remote")))
    busy_hive(setup, **{**reading, **changes})
    assert reason in setup.launcher.reserve_room(request, selected)


@pytest.mark.feature("front-door-cpu-share")
def test_front_door_keeps_the_physical_cap_of_the_workstation(setup: SimpleNamespace) -> None:
    request, selected = launch_request(setup, "master", "master@fixture")
    write_hive(setup, id="root", max_agents=0)
    busy_hive(setup)
    setup.store.redis.set(headroom.key("root"), setup.store.redis.get(headroom.key("remote")))
    assert "0 of 0 places" in setup.launcher.reserve_room(request, replace(selected, hive="root"))


@pytest.mark.feature("front-door-cpu-share")
def test_fresh_check_exercises_front_door_and_protected_refusals() -> None:
    from scripts.feature_checks.registered.front_door_cpu_share import check

    assert check()


@pytest.mark.feature("front-door-cpu-share")
def test_fresh_check_detects_a_lost_front_door_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.registered.front_door_cpu_share import check
    from scripts.swarm_v2 import front_door

    monkeypatch.setattr(front_door, "holds", lambda _slug, _seat: False)
    assert not check()


@pytest.mark.feature("front-door-cpu-share")
def test_fresh_check_detects_an_exemption_leaking_to_backend_masters(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.registered.front_door_cpu_share import check
    from scripts.swarm_v2 import front_door

    monkeypatch.setattr(front_door, "holds", lambda _slug, _seat: True)
    assert not check()
