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


@pytest.mark.feature("master-hive-list-up")
def test_the_tick_counts_the_list_wait_as_a_placement_wait() -> None:
    from scripts.swarm.seat_spawn import room_refused
    from scripts.swarm.tick import SpawnError

    assert room_refused(SpawnError("no listed master hive is live: root", "unavailable"))
    assert room_refused(SpawnError("no listed master hive is this host: vm is not root", "unavailable"))
    assert not room_refused(SpawnError("the master pane did not start", "unavailable"))
