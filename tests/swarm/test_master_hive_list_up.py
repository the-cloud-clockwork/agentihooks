"""Master hive list: master up and local master launches refuse on a host that is not the listed master hive."""

from typing import Any

import pytest

from scripts.swarm.store import RedisStore, SwarmError
from tests.hive.test_controller_launch import setup as setup
from tests.swarm.test_tick import FakeRuntime, store  # noqa: F401

AT = 1_791_380_000_000


def hive(swarm: RedisStore, name: str, beat: int) -> None:
    from scripts.hive import registry

    registry.update(swarm.redis, name, ["ui=yes"])
    slots = [{"harness": "claude", "account": "one", "kind": "subscription"}]
    registry.beat(swarm.redis, name, {"heartbeat_at": beat, "slots": slots, "repos": ["/repo"]})


def on_host(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: host)


def never_asked(question: str) -> str:
    raise AssertionError(f"master up asked {question}")


@pytest.mark.feature("master-hive-list-up")
def test_master_up_on_an_unlisted_host_is_refused(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from scripts.swarm import master_launch

    hive(store, "root", AT)
    hive(store, "vm", AT)
    store.update("sw", master_hives=["root"])
    on_host(monkeypatch, "vm")
    runtime = FakeRuntime()
    with pytest.raises(SwarmError, match="no listed master hive is this host: vm is not root"):
        master_launch.up(store, "sw", runtime, AT, master_launch.NEW, never_asked, print)
    assert not runtime.spawned


@pytest.mark.feature("master-hive-list-up")
def test_master_up_waits_when_no_listed_hive_is_live(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from scripts.swarm import master_launch

    hive(store, "root", 1)
    store.update("sw", master_hives=["root"])
    on_host(monkeypatch, "root")
    with pytest.raises(SwarmError, match="no listed master hive is live: root"):
        master_launch.up(store, "sw", FakeRuntime(), AT, master_launch.REPLACE, never_asked, print)


@pytest.mark.feature("master-hive-list-up")
@pytest.mark.parametrize(
    ("listed", "host", "root_beat", "vm_beat", "refused"),
    [
        ([], "vm", 1, AT, ""),
        (["root"], "root", AT, AT, ""),
        (["root", "vm"], "vm", AT, AT, "no listed master hive is this host: vm is not root"),
        (["root", "vm"], "vm", 1, AT, ""),
        (["vm", "root"], "root", AT, 1, ""),
        (["root"], "root", 1, AT, "no listed master hive is live: root"),
    ],
)
def test_the_master_home_refusal_follows_the_first_live_listed_hive(
    listed: list[str], host: str, root_beat: int, vm_beat: int, refused: str
) -> None:
    from scripts.hive import placement, registry

    hives = [
        {**registry._default("root", "yes"), "heartbeat_at": root_beat},
        {**registry._default("vm", "yes"), "heartbeat_at": vm_beat},
    ]
    assert placement.master_home_refusal(hives, listed, host, AT) == refused


@pytest.mark.feature("master-hive-list-up")
def test_a_local_controller_refuses_the_master_on_an_unlisted_host(setup: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from scripts.swarm.controller import FencedRuntime
    from scripts.swarm.tick import SpawnError
    from tests.hive.test_controller_launch import write_hive

    write_hive(setup, id="root", ui="yes", excluded=[])
    setup.store.update(setup.config.slug, master_hives=["root"])
    fenced = FencedRuntime(setup.store, setup.config.slug, setup.held, setup.herdr, "local")
    on_host(monkeypatch, "vm")
    assert fenced.placement_refusal("master", {}) == "no listed master hive is this host: vm is not root"
    with pytest.raises(SpawnError, match="no listed master hive is this host"):
        fenced.spawn(replace(setup.config, master_hives=["root"]), "master", "master-1", {})
    setup.herdr.spawn.assert_not_called()
    on_host(monkeypatch, "root")
    assert fenced.placement_refusal("master", {}) == ""
    assert fenced.placement_refusal("eng", {"id": "task"}) == ""


UNLISTED = "no listed master hive is this host: vm is not root"


def listed_root_on_vm(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import lease

    hive(swarm, "root", lease.now_ms(swarm))
    swarm.update("sw", master_hives=["root"])
    on_host(monkeypatch, "vm")


def fenced_at(swarm: RedisStore, deployment: str, memo: dict[str, bool] | None = None) -> Any:
    from types import SimpleNamespace

    from scripts.swarm import lease
    from scripts.swarm.controller import FencedRuntime

    runtime = SimpleNamespace(hive_launch=SimpleNamespace(herdr=SimpleNamespace(pass_memo=memo)))
    held = lease.acquire(swarm, "sw", "controller")
    assert held
    return FencedRuntime(swarm, "sw", held, runtime, deployment)


@pytest.mark.feature("master-hive-list-up")
@pytest.mark.parametrize(
    ("lane", "refused", "home"),
    [
        ("master", "", ""),
        ("master", "the cluster has no room", "the cluster has no room"),
        ("master", "the local machine takes master work", UNLISTED),
        ("eng", "the local machine takes eng work", "the local machine takes eng work"),
    ],
)
def test_a_distributed_controller_checks_the_list_only_for_a_master_bound_for_this_machine(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    lane: str,
    refused: str,
    home: str,
) -> None:
    listed_root_on_vm(store, monkeypatch)
    assert fenced_at(store, "distributed")._master_home(lane, refused) == home


@pytest.mark.feature("master-hive-list-up")
def test_a_distributed_controller_reads_the_workstation_herdr_from_the_pass_memo(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import herdr_host

    listed_root_on_vm(store, monkeypatch)
    monkeypatch.setattr(herdr_host, "server_running", lambda _env: False)
    fenced = fenced_at(store, "distributed", {"workstation_herdr": True})
    assert fenced._master_home("master", "the workstation hive spawns master work") == UNLISTED


@pytest.mark.feature("master-hive-list-up")
def test_the_list_refusal_records_a_master_placement_wait(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from scripts.hive import placement_waits
    from scripts.swarm import lease

    before = lease.now_ms(store)
    listed_root_on_vm(store, monkeypatch)
    assert fenced_at(store, "local")._master_home("master", "") == UNLISTED
    row = placement_waits.read(store, "sw")["master"]
    assert (row["lane"], row["reason"]) == ("master", UNLISTED)
    assert before <= row["started_at"] == row["seen_at"] <= lease.now_ms(store)


ROOT_IS_NOT_VM = "no listed master hive is this host: root is not vm"


def two_listed_hives(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, host: str, at: int) -> None:
    hive(swarm, "root", at)
    hive(swarm, "vm", at)
    swarm.update("sw", master_hives=["root", "vm"])
    on_host(monkeypatch, host)


@pytest.mark.feature("master-hive-list-up")
def test_a_local_controller_starts_each_seat_only_on_the_hive_of_that_seat(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import placement_waits
    from scripts.swarm import lease

    two_listed_hives(store, monkeypatch, "root", lease.now_ms(store))
    fenced = fenced_at(store, "local")
    second = {"id": "master-2", "seat": "master-2@sw"}
    assert fenced._master_home("master", "", {}) == ""
    assert fenced._master_home("master", "", second) == ROOT_IS_NOT_VM
    assert {key: row["reason"] for key, row in placement_waits.read(store, "sw").items()} == {
        "master-2": ROOT_IS_NOT_VM
    }
    on_host(monkeypatch, "vm")
    assert fenced._master_home("master", "", second) == ""
    assert fenced._master_home("master", "", {}) == UNLISTED


@pytest.mark.feature("master-hive-list-up")
def test_a_new_master_beside_the_front_door_starts_only_on_the_next_listed_hive(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import master_launch
    from scripts.swarm.store import MASTER, AgentRecord
    from scripts.swarm_v2 import masters

    two_listed_hives(store, monkeypatch, "root", AT)
    masters.MasterSeats(store.redis).set_count("sw", 2)
    front = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, harness="claude", seat="master@sw", started_at=5)
    store.put_agent("sw", front)
    runtime = FakeRuntime()
    runtime.live.add(front.name)
    beside: list[str] = []
    monkeypatch.setattr(master_launch, "_beside", lambda *_: beside.append("master-2"))
    with pytest.raises(SwarmError, match=ROOT_IS_NOT_VM):
        master_launch.up(store, "sw", runtime, AT, master_launch.NEW, never_asked, print)
    assert (beside, runtime.spawned) == ([], [])
    on_host(monkeypatch, "vm")
    master_launch.up(store, "sw", runtime, AT, master_launch.NEW, never_asked, print)
    assert beside == ["master-2"]


@pytest.mark.feature("master-hive-list-up")
def test_a_numbered_master_resumes_only_on_the_next_listed_hive(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from scripts.swarm import master_launch
    from scripts.swarm.store import MASTER, AgentRecord

    two_listed_hives(store, monkeypatch, "root", AT)
    second = AgentRecord("master@a1b2c3-0006", MASTER, "master-2", harness="claude", seat="master-2@sw", started_at=5)
    resumed: list[str] = []
    monkeypatch.setattr(master_launch, "_previous", lambda *_: SimpleNamespace(agent=second))
    monkeypatch.setattr(master_launch, "_why", lambda *_: "")
    monkeypatch.setattr(master_launch, "_resume", lambda *_: resumed.append(second.name))
    with pytest.raises(SwarmError, match=f"^{ROOT_IS_NOT_VM}$"):
        master_launch.up(store, "sw", FakeRuntime(), AT, master_launch.LAST, never_asked, print)
    assert resumed == []
    on_host(monkeypatch, "vm")
    master_launch.up(store, "sw", FakeRuntime(), AT, master_launch.LAST, never_asked, print)
    assert resumed == [second.name]


@pytest.mark.feature("master-hive-list-up")
def test_the_tick_counts_the_list_wait_as_a_placement_wait() -> None:
    from scripts.swarm.seat_spawn import room_refused
    from scripts.swarm.tick import SpawnError

    assert room_refused(SpawnError("no listed master hive is live: root", "unavailable"))
    assert room_refused(SpawnError("no listed master hive is this host: vm is not root", "unavailable"))
    assert not room_refused(SpawnError("the master pane did not start", "unavailable"))
